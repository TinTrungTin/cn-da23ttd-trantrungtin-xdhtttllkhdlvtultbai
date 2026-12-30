import os
import requests
from dotenv import load_dotenv

load_dotenv()

api_key = os.getenv("GEMINI_API_KEY", "").strip()

if not api_key:
    raise SystemExit("Chưa có GEMINI_API_KEY trong file .env")

url = "https://generativelanguage.googleapis.com/v1beta/models"

response = requests.get(
    url,
    headers={"x-goog-api-key": api_key},
    timeout=30
)

response.raise_for_status()

for model in response.json().get("models", []):
    methods = model.get("supportedGenerationMethods", [])

    if "generateContent" in methods:
        print(model["name"])