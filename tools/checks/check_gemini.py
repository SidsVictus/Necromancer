import asyncio
import httpx
import os
from dotenv import load_dotenv

load_dotenv()
GEMINI_KEY = os.getenv("GEMINI_API_KEY", "")

PROMPT = """Classify this GitHub repo as ELIGIBLE or INELIGIBLE.
Output ONLY a JSON object: {"eligibility": "ELIGIBLE|INELIGIBLE", "reason": "..."}

Repo: pallets/flask
README: Flask is a lightweight WSGI web application framework.
Dependencies: {"flask": "3.0.0"}
Last commit: 5 days ago"""

async def test():
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.6-flash:generateContent?key={GEMINI_KEY}",
            json={"contents": [{"parts": [{"text": PROMPT}]}]}
        )
        print("Status:", resp.status_code)
        if resp.status_code == 200:
            data = resp.json()
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            print("Response:", text)
        else:
            print("Error:", resp.text[:500])

asyncio.run(test())
