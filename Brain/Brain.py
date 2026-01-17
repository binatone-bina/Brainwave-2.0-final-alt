import os
import sys
import json
import time
import PyPDF2
import requests 
from dotenv import load_dotenv
from pydantic import BaseModel, Field
from google import genai
from google.genai import types
from google.genai import errors

# --- 🔧 SETUP PATHS ---
current_dir = os.path.dirname(os.path.abspath(__file__))
parent_dir = os.path.dirname(current_dir)
voice_folder_path = os.path.join(parent_dir, "Voice_Confidence")
sys.path.append(voice_folder_path)

# Try importing voice, ignore if fails (server mode doesn't strictly need local voice)
try:
    import voice
except ImportError:
    voice = None

load_dotenv()

# --- 1. CONFIGURATION ---
key_1 = os.getenv("GEMINI_KEY_TOPICS")
key_2 = os.getenv("GEMINI_KEY_ASKER")
key_3 = os.getenv("GEMINI_KEY_GRADER")

WEBHOOK_URL = "https://vgamai.app.n8n.cloud/webhook-test/b1bd00ca-d5a8-4cb9-af5c-e9e11fee4410" 

if not key_1 or not key_2 or not key_3:
    print("❌ ERROR: Please ensure you have 3 keys in your .env file")
    # exit() # Commented out to prevent server crash if keys missing during dev

client_topics = genai.Client(api_key=key_1)
client_asker  = genai.Client(api_key=key_2)
client_grader = genai.Client(api_key=key_3)

TARGET_JOB_DESCRIPTION = "Software Engineer"

# --- 2. SCHEMAS ---
class AnswerGrade(BaseModel):
    is_correct: bool = Field(description="True if the answer is factually valid.")
    score: int = Field(description="Score from 0-100 based on quality, depth, and clarity.")
    feedback: str = Field(description="Short constructive feedback.")

class TopicGenerator(BaseModel):
    topics: list[str] = Field(description="List of 3 technical topics.")

# --- 3. THE BRAIN CLASS ---
class AdaptiveInterviewer:
    def __init__(self, resume_text, job_description):
        self.job_description = job_description
        self.resume_text = resume_text
        
        # Voice fallback
        self.voice_bot = None
        if voice:
            try:
                self.voice_bot = voice.VoiceSystem()
            except:
                try: self.voice_bot = voice.VoiceAnalyzer()
                except: pass
        
        # Scoring Storage
        self.skill_scores = [] 
        self.current_skill_score = 0 
        
        # Initialize
        self.topics = self._get_topics_from_resume(resume_text)
        if not self.topics:
            self.topics = ["General Technical Skills", "Problem Solving", "Experience"]
            
        print(f"✅ Topics Locked: {self.topics}")
        
        self.current_topic_index = 0
        self.difficulty_level = 2 
        self.current_question_text = ""
        self.questions_asked_in_current_topic = 0
        self.correct_answers_in_current_topic = 0

    def _safe_api_call(self, client_instance, model, contents, config=None):
        try:
            time.sleep(1)
            if config:
                return client_instance.models.generate_content(model=model, contents=contents, config=config)
            return client_instance.models.generate_content(model=model, contents=contents)
        except Exception as e:
            print(f"⚠️ API Error: {e}")
            return None

    def _get_topics_from_resume(self, text):
        prompt = f"""
        You are a Technical Recruiter.
        RESUME: {text[:2000]}...
        TARGET JOB: {self.job_description}
        TASK: Identify the TOP 3 most important technical skills or topics to interview on.
        """
        response = self._safe_api_call(
            client_instance=client_topics, 
            model="gemini-flash-latest",
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=TopicGenerator
            )
        )
        if response and response.text:
            try:
                return json.loads(response.text)['topics']
            except:
                pass
        return ["Technical Experience", "Project Work", "Problem Solving"]

    def generate_question(self):
        if self.current_topic_index >= len(self.topics):
            return "Interview Complete."

        topic = self.topics[self.current_topic_index]
        prompt = f"""
        You are a technical interviewer.
        CONTEXT:
        - Job Role: {self.job_description}
        - Topic: {topic}
        - Difficulty: {self.difficulty_level}/3 (1=Easy, 3=Hard)
        - Previous Question: {self.current_question_text}
        
        TASK:
        Ask ONE direct, professional interview question about {topic}.
        - Keep it under 20 words.
        - Do not repeat previous questions.
        """
        response = self._safe_api_call(
            client_instance=client_asker,
            model="gemini-flash-latest",
            contents=prompt
        )
        
        if response and response.text:
            self.current_question_text = response.text.strip()
        else:
            self.current_question_text = f"Tell me about your experience with {topic}."
            
        # Webhook
        try:
            requests.post(WEBHOOK_URL, json={"text": self.current_question_text})
        except: pass

        return self.current_question_text

    def evaluate_answer(self, user_answer):
        # 1. Handle Empty/Garbage Input locally to save API tokens
        if not user_answer or len(user_answer.strip()) < 5:
            return {"score": 10, "feedback": "Answer was too short or inaudible.", "status": "CONTINUE"}

        prompt = f"""
        You are a strict technical interviewer.
        Question: "{self.current_question_text}"
        User Answer: "{user_answer}"
        
        TASK: Grade this answer.
        - Score (0-100): 
            - 90-100: Perfect, deep, clear.
            - 70-89: Good, correct but maybe shallow.
            - 40-69: Vague or partially correct.
            - 0-39: Wrong or irrelevant.
        - Is Correct: Boolean.
        - Feedback: 1 sentence critique.
        """
        
        response = self._safe_api_call(
            client_instance=client_grader,
            model="gemini-flash-latest",
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=AnswerGrade
            )
        )
        
        score = 0
        feedback = "Could not evaluate."
        is_correct = False

        if response and response.text:
            try:
                data = json.loads(response.text)
                score = data.get('score', 0)
                feedback = data.get('feedback', '')
                is_correct = data.get('is_correct', False)
            except:
                pass

        # Logic Update
        self.questions_asked_in_current_topic += 1
        
        if is_correct:
            self.correct_answers_in_current_topic += 1
            # Increase difficulty if doing well
            if score > 80: self.difficulty_level = min(3, self.difficulty_level + 1)
        else:
            # Decrease difficulty if struggling
            self.difficulty_level = max(1, self.difficulty_level - 1)

        # Topic Transition Logic
        status = "CONTINUE"
        if self.questions_asked_in_current_topic >= 3:
            self._move_next_topic()
            status = "SWITCHED_TOPIC"
            
        return {
            "score": score,
            "feedback": feedback,
            "status": status
        }

    def _move_next_topic(self):
        self.current_topic_index += 1
        self.questions_asked_in_current_topic = 0
        self.correct_answers_in_current_topic = 0
        self.difficulty_level = 2 

    def get_human_input(self):
        if self.voice_bot:
            return self.voice_bot.listen()
        return input("Type answer: ")

def extract_text_from_pdf(pdf_path):
    try:
        text = ""
        with open(pdf_path, 'rb') as file:
            reader = PyPDF2.PdfReader(file)
            for page in reader.pages: text += page.extract_text() + "\n"
        return text
    except: return ""

if __name__ == "__main__":
    # Local Test Mode
    bot = AdaptiveInterviewer("Python developer with React experience.", "Software Engineer")
    print(bot.generate_question())