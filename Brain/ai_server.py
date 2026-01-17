import os
import shutil
import json
import base64
import numpy as np
import uvicorn
import joblib
import librosa
import soundfile as sf
import io
import speech_recognition as sr
from fastapi import FastAPI, WebSocket, UploadFile, File, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

# --- CUSTOM MODULES ---
import Brain
import features  # Uses the file we just created

app = FastAPI()

# --- CONFIGURATION ---
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- GLOBAL VARIABLES & MODEL LOADING ---
VOICE_MODEL = None
RECOGNIZER = sr.Recognizer()

# Load the Confidence Model (Logic from voice.py)
try:
    model_path = os.path.join("Voice_Confidence", "confidence_rf_model.pkl")
    if os.path.exists(model_path):
        VOICE_MODEL = joblib.load(model_path)
        print("✅ Confidence Model Loaded Successfully.")
    else:
        print("⚠️ Voice Model not found at 'Voice_Confidence/confidence_rf_model.pkl'. Using fallback mode.")
except Exception as e:
    print(f"⚠️ Error loading model: {e}")

# --- HELPER: LINGUISTIC PENALTY (From voice.py) ---
def get_linguistic_penalty(audio_chunk):
    try:
        flatness = librosa.feature.spectral_flatness(y=audio_chunk)
        avg_flatness = np.mean(flatness)
        # If sound is too flat (like white noise/silence), penalize it
        if avg_flatness < 0.01:
            return 0.5
    except:
        pass
    return 1.0

# --- ROUTE: PARSE PDF ---
@app.post("/parse-pdf")
async def parse_pdf(file: UploadFile = File(...)):
    try:
        temp_filename = f"temp_{file.filename}"
        with open(temp_filename, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
        text = Brain.extract_text_from_pdf(temp_filename)
        os.remove(temp_filename)
        return {"status": "success", "text": text}
    except Exception as e:
        return {"status": "error", "error": str(e)}
'''
# --- WEBSOCKET: MAIN INTELLIGENCE ---
@app.websocket("/ws/audio")
async def audio_endpoint(websocket: WebSocket):
    await websocket.accept()
    print("✅ Client connected to AI Brain")

    interviewer = None
    accumulated_audio = [] # To store full answer for STT

    try:
        while True:
            message = await websocket.receive_text()
            
            # --- HANDLE "NaN" ERROR (Common in JSON) ---
            if "NaN" in message:
                message = message.replace("NaN", "0")
            
            data = json.loads(message)

            # 1. INITIALIZE SESSION
            if "resumeText" in data:
                print("📄 Initializing Interviewer...")
                interviewer = Brain.AdaptiveInterviewer(data["resumeText"], data.get("jobDescription", ""))
                first_q = interviewer.generate_question()
                await websocket.send_json({"type": "question", "text": first_q, "speak": True})

            # 2. REAL-TIME AUDIO PROCESSING
            # 2. REAL-TIME AUDIO PROCESSING
            elif "bytes" in data:
                raw_data = data["bytes"]
                audio_bytes = None

                # --- SMART DECODE: Handle List vs String ---
                try:
                    if isinstance(raw_data, list):
                        # Frontend sent a raw array of numbers (Uint8Array)
                        # Convert list of integers back to bytes
                        audio_bytes = bytes(raw_data)
                    elif isinstance(raw_data, str):
                        # Frontend sent a Base64 string
                        audio_bytes = base64.b64decode(raw_data)
                    else:
                        print(f"⚠️ Unknown audio format type: {type(raw_data)}")
                        continue # Skip this chunk
                except Exception as decode_err:
                    print(f"❌ Decode Error: {decode_err}")
                    continue

                # Use soundfile to read bytes into numpy array
                try:
                    with io.BytesIO(audio_bytes) as audio_io:
                        # sf.read handles WAV/WebM headers automatically
                        y, sr_rate = sf.read(audio_io)
                        
                        # If stereo, convert to mono
                        if len(y.shape) > 1:
                            y = np.mean(y, axis=1)

                        # Store raw bytes for later STT
                        accumulated_audio.append(audio_bytes)

                        # --- LOGIC FROM VOICE.PY ---
                        if VOICE_MODEL:
                            # 1. Extract Features
                            feats = features.extract_features(y, sr_rate)
                            
                            # 2. Predict Probability
                            # [0] is class 0, [1] is class 1 (Confident). We want [1].
                            raw_score = VOICE_MODEL.predict_proba(feats)[0][1] * 100
                            
                            # 3. Apply Penalty
                            penalty = get_linguistic_penalty(y)
                            final_score = raw_score * penalty
                        else:
                            # Fallback if no model
                            rms = np.mean(librosa.feature.rms(y=y))
                            final_score = min(100, rms * 1000)

                        # Send Score to React
                        await websocket.send_json({
                            "type": "realtime_feed",
                            "audioConfidence": float(final_score)
                        })
                except Exception as e:
                    # Often happens with tiny empty chunks or headerless raw PCM
                    # print(f"Audio Read Error: {e}") 
                    pass
            # 3. END OF ANSWER (Process Full Audio)
            elif "text" in data and data["text"] == "STOP_ANSWER":
                print("🛑 Finalizing Answer...")
                
                user_text = ""
                
                # --- STT LOGIC FROM VOICE.PY ---
                if accumulated_audio:
                    print(f"📝 Transcribing {len(accumulated_audio)} chunks...")
                    try:
                        # Combine all bytes
                        full_audio_bytes = b''.join(accumulated_audio)
                        
                        # Convert to AudioData for SpeechRecognition
                        # We need to ensure format compatibility (PCM WAV usually best)
                        with io.BytesIO(full_audio_bytes) as combined_io:
                            # Read as float array
                            y_full, sr_full = sf.read(combined_io)
                            # Convert to Int16 (required for SR)
                            y_int16 = (y_full * 32767).astype(np.int16)
                            # Create AudioData
                            audio_data = sr.AudioData(y_int16.tobytes(), sr_full, 2)
                            
                            # Recognize
                            user_text = RECOGNIZER.recognize_google(audio_data)
                            print(f"🗣️ User Said: {user_text}")
                    
                    except sr.UnknownValueError:
                        print("❌ STT could not understand audio")
                        user_text = "(Inaudible response)"
                    except Exception as e:
                        print(f"❌ STT Error: {e}")
                        user_text = "(Error processing audio)"
                
                # Reset Buffer
                accumulated_audio = []

                # Grade with Brain
                if interviewer:
                    grade = interviewer.evaluate_answer(user_text)
                    
                    await websocket.send_json({
                        "type": "user_transcription",
                        "user_transcription": user_text,
                        "scores": {"answer_score": grade["score"], "feedback": grade["feedback"]}
                    })

                    # Next Question
                    next_q = interviewer.generate_question()
                    if next_q == "Interview Complete.":
                        await websocket.send_json({"type": "end"})
                    else:
                        await websocket.send_json({"type": "question", "text": next_q, "speak": True})

    except WebSocketDisconnect:
        print("❌ Client Disconnected")
'''
'''
# --- WEBSOCKET: MAIN INTELLIGENCE ---
@app.websocket("/ws/audio")
async def audio_endpoint(websocket: WebSocket):
    await websocket.accept()
    print("✅ Client connected to AI Brain")

    interviewer = None
    accumulated_audio = [] # To store full answer for STT

    try:
        while True:
            # 1. RECEIVE GENERIC MESSAGE (TEXT OR BYTES)
            # We use .receive() instead of .receive_text() to avoid crashing on binary audio
            message = await websocket.receive()

            data = {}
            audio_bytes = None

            # 2. DETERMINE MESSAGE TYPE
            if "text" in message:
                # Case A: JSON Message (Resume data, Stop signals, or Base64 audio)
                try:
                    data = json.loads(message["text"])
                except:
                    # Ignore non-JSON text
                    continue
            
            elif "bytes" in message:
                # Case B: Binary Message (Raw Audio Bytes from Frontend)
                audio_bytes = message["bytes"]

            # 3. PROCESS THE DATA
            
            # --- A. INITIALIZATION ---
            if "resumeText" in data:
                print("📄 Initializing Interviewer...")
                interviewer = Brain.AdaptiveInterviewer(data["resumeText"], data.get("jobDescription", ""))
                first_q = interviewer.generate_question()
                await websocket.send_json({"type": "question", "text": first_q, "speak": True})

            # --- B. REAL-TIME AUDIO PROCESSING ---
            # Check if we got raw bytes (Case B) OR Base64 string (Case A)
            if audio_bytes is None and "bytes" in data:
                # Handle Base64 encoded audio
                try:
                    raw_val = data["bytes"]
                    if isinstance(raw_val, str):
                        audio_bytes = base64.b64decode(raw_val)
                    elif isinstance(raw_val, list):
                        audio_bytes = bytes(raw_val)
                except:
                    pass

            # If we have audio data (from either source), process it
            if audio_bytes:
                try:
                    # Use soundfile to read bytes into numpy array
                    with io.BytesIO(audio_bytes) as audio_io:
                        y, sr_rate = sf.read(audio_io)
                        
                        # Stereo to Mono
                        if len(y.shape) > 1:
                            y = np.mean(y, axis=1)

                        accumulated_audio.append(audio_bytes)

                        # --- LOGIC FROM VOICE.PY ---
                        if VOICE_MODEL:
                            feats = features.extract_features(y, sr_rate)
                            raw_score = VOICE_MODEL.predict_proba(feats)[0][1] * 100
                            penalty = get_linguistic_penalty(y)
                            final_score = raw_score * penalty
                        else:
                            # Fallback
                            rms = np.mean(librosa.feature.rms(y=y))
                            final_score = min(100, rms * 1000)

                        await websocket.send_json({
                            "type": "realtime_feed",
                            "audioConfidence": float(final_score)
                        })
                except Exception as e:
                    # Ignore tiny/empty chunks that confuse the audio reader
                    pass

            # --- C. END OF ANSWER (STT & Grading) ---
            elif "text" in data and data["text"] == "STOP_ANSWER":
                print("🛑 Finalizing Answer...")
                user_text = ""
                
                # Perform STT
                if accumulated_audio:
                    try:
                        full_audio_bytes = b''.join(accumulated_audio)
                        with io.BytesIO(full_audio_bytes) as combined_io:
                            y_full, sr_full = sf.read(combined_io)
                            y_int16 = (y_full * 32767).astype(np.int16)
                            audio_data = sr.AudioData(y_int16.tobytes(), sr_full, 2)
                            user_text = RECOGNIZER.recognize_google(audio_data)
                            print(f"🗣️ User Said: {user_text}")
                    except:
                        user_text = "(No speech detected)"
                
                accumulated_audio = [] # Reset

                # Grade Answer
                if interviewer:
                    grade = interviewer.evaluate_answer(user_text)
                    if interviewer:
                        grade = interviewer.evaluate_answer(user_text)
                        
                        # ADD THIS PRINT TO SEE THE GEMINI GRADE
                        print(f"🎓 Gemini Grade: {grade['score']}/100") 

                        await websocket.send_json({
                            "type": "user_transcription",
                            "user_transcription": user_text,
                            "scores": {"answer_score": grade["score"], "feedback": grade["feedback"]}
                        })
                    await websocket.send_json({
                        "type": "user_transcription",
                        "user_transcription": user_text,
                        "scores": {"answer_score": grade["score"], "feedback": grade["feedback"]}
                    })
     # ... inside the if VOICE_MODEL block ...
                    if VOICE_MODEL:
                            feats = features.extract_features(y, sr_rate)
                            raw_score = VOICE_MODEL.predict_proba(feats)[0][1] * 100
                            penalty = get_linguistic_penalty(y)
                            final_score = raw_score * penalty
                            
                            # ADD THIS PRINT TO SEE THE REAL AI NUMBER
                            print(f"🎙️ AI Confidence: {final_score:.2f}%") 

                    else:
                            rms = np.mean(librosa.feature.rms(y=y))
                            final_score = min(100, rms * 1000)
                            print(f"🔊 Volume Score: {final_score:.2f}%")   

                    # Next Question
                    next_q = interviewer.generate_question()
                    if next_q == "Interview Complete.":
                        await websocket.send_json({"type": "end"})
                    else:
                        await websocket.send_json({"type": "question", "text": next_q, "speak": True})

    except WebSocketDisconnect:
        print("❌ Client Disconnected")
    except Exception as e:
        print(f"⚠️ Server Error: {e}")
        '''

# --- WEBSOCKET: MAIN INTELLIGENCE ---
@app.websocket("/ws/audio")
async def audio_endpoint(websocket: WebSocket):
    await websocket.accept()
    print("✅ Client connected to AI Brain")

    interviewer = None
    
    # CHANGE 1: We will store decoded numpy arrays, not raw bytes
    audio_buffer = [] 

    try:
        while True:
            message = await websocket.receive()
            
            data = {}
            audio_bytes = None

            if "text" in message:
                try: data = json.loads(message["text"])
                except: continue
            elif "bytes" in message:
                audio_bytes = message["bytes"]

            # --- INITIALIZATION ---
            if "resumeText" in data:
                print("📄 Initializing Interviewer...")
                interviewer = Brain.AdaptiveInterviewer(data["resumeText"], data.get("jobDescription", ""))
                first_q = interviewer.generate_question()
                await websocket.send_json({"type": "question", "text": first_q, "speak": True})

            # --- AUDIO PROCESSING ---
            if audio_bytes is None and "bytes" in data:
                try:
                    raw_val = data["bytes"]
                    if isinstance(raw_val, str): audio_bytes = base64.b64decode(raw_val)
                    elif isinstance(raw_val, list): audio_bytes = bytes(raw_val)
                except: pass

            if audio_bytes:
                try:
                    with io.BytesIO(audio_bytes) as audio_io:
                        # Read the chunk
                        y, sr_rate = sf.read(audio_io)
                        
                        # Stereo to Mono
                        if len(y.shape) > 1: y = np.mean(y, axis=1)

                        # CHANGE 2: Add valid audio to our clean buffer
                        if len(y) > 0:
                            audio_buffer.append(y)

                        # Confidence Score
                        if VOICE_MODEL:
                            feats = features.extract_features(y, sr_rate)
                            raw_score = VOICE_MODEL.predict_proba(feats)[0][1] * 100
                            penalty = get_linguistic_penalty(y)
                            final_score = raw_score * penalty
                        else:
                            rms = np.mean(librosa.feature.rms(y=y))
                            final_score = min(100, rms * 1000)

                        await websocket.send_json({
                            "type": "realtime_feed",
                            "audioConfidence": float(final_score)
                        })
                except Exception as e:
                    pass

            # --- END OF ANSWER ---
            elif "text" in data and data["text"] == "STOP_ANSWER":
                print("🛑 Finalizing Answer...")
                user_text = ""
                
                # CHANGE 3: Reconstruct audio from clean numpy arrays
                if len(audio_buffer) > 0:
                    try:
                        # Combine all chunks
                        full_audio = np.concatenate(audio_buffer)
                        
                        # Convert to int16 (standard PCM)
                        # We assume standard 44100Hz or 48000Hz from browser.
                        # Usually browser sends 48k or 44.1k. We'll assume the last sr_rate we saw.
                        # If unknown, default to 44100.
                        target_sr = 44100
                        
                        # Normalize and convert to PCM
                        y_int16 = (full_audio * 32767).astype(np.int16)
                        
                        # Create AudioData for Google Recognizer
                        audio_data = sr.AudioData(y_int16.tobytes(), target_sr, 2)
                        
                        user_text = RECOGNIZER.recognize_google(audio_data)
                        print(f"🗣️ User Said: {user_text}")
                    
                    except Exception as e:
                        print(f"⚠️ Transcription Error: {e}")
                        user_text = "(No speech detected)"
                else:
                    print("⚠️ Buffer empty (No audio received)")

                # Reset buffer for next question
                audio_buffer = []

                if interviewer:
                    grade = interviewer.evaluate_answer(user_text)
                    print(f"🎓 Gemini Grade: {grade['score']}/100")

                    await websocket.send_json({
                        "type": "user_transcription",
                        "user_transcription": user_text,
                        "scores": {"answer_score": grade["score"], "feedback": grade["feedback"]}
                    })

                    next_q = interviewer.generate_question()
                    if next_q == "Interview Complete.":
                        await websocket.send_json({"type": "end"})
                    else:
                        await websocket.send_json({"type": "question", "text": next_q, "speak": True})

    except WebSocketDisconnect:
        print("❌ Client Disconnected")
    except Exception as e:
        print(f"⚠️ Server Error: {e}")


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8001)