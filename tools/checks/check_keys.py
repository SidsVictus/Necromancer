from dotenv import load_dotenv
import os
load_dotenv()
keys = ['GEMINI_API_KEY', 'OPENROUTER_API_KEY', 'MISTRAL_API_KEY', 'NVIDIA_API_KEY', 'GROQ_API_KEY']
for k in keys:
    v = os.getenv(k, '')
    status = "SET" if v else "NOT SET"
    print(k + ": " + status + " (" + str(len(v)) + " chars)")
