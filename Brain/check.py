import os
from dotenv import load_dotenv
from google import genai

load_dotenv()
api_key = os.getenv("GEMINI_KEY_TOPICS")

print("--- RAW MODEL LIST ---")
try:
    client = genai.Client(api_key=api_key)
    # Just print the model object directly to see available attributes
    for m in client.models.list():
        # Try to print name, fallback to string representation
        try:
            print(f"FOUND: {m.name}") 
        except:
            print(f"FOUND: {m}")
            
except Exception as e:
    print(f"❌ CRITICAL ERROR: {e}")