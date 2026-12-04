import asyncio
import httpx
import json
import os
from dotenv import load_dotenv

load_dotenv()

GEMINI_KEY = os.getenv("GEMINI_API_KEY", "")
OPENROUTER_KEY = os.getenv("OPENROUTER_API_KEY", "")
MISTRAL_KEY = os.getenv("MISTRAL_API_KEY", "")

PROMPT = """Classify this GitHub repo as ELIGIBLE or INELIGIBLE.
Output ONLY a JSON object: {"eligibility": "ELIGIBLE|INELIGIBLE", "reason": "..."}

Repo: pallets/flask
README: Flask is a lightweight WSGI web application framework.
Dependencies: {"flask": "3.0.0"}
Last commit: 5 days ago"""


async def test_gemini():
    if not GEMINI_KEY:
        print("GEMINI: No API key found")
        return
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key={GEMINI_KEY}",
                json={"contents": [{"parts": [{"text": PROMPT}]}]}
            )
            if resp.status_code == 200:
                data = resp.json()
                text = data["candidates"][0]["content"]["parts"][0]["text"]
                print(f"GEMINI: OK - {text[:100]}")
            else:
                print(f"GEMINI: HTTP {resp.status_code} - {resp.text[:200]}")
    except Exception as e:
        print(f"GEMINI: ERROR - {e}")


async def test_openrouter():
    if not OPENROUTER_KEY:
        print("OPENROUTER: No API key found")
        return
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers={"Authorization": f"Bearer {OPENROUTER_KEY}"},
                json={
                    "model": "meta-llama/llama-3.3-70b-instruct:free",
                    "messages": [{"role": "user", "content": PROMPT}],
                    "temperature": 0.1,
                    "max_tokens": 200,
                }
            )
            if resp.status_code == 200:
                data = resp.json()
                text = data["choices"][0]["message"]["content"]
                print(f"OPENROUTER: OK - {text[:100]}")
            else:
                print(f"OPENROUTER: HTTP {resp.status_code} - {resp.text[:200]}")
    except Exception as e:
        print(f"OPENROUTER: ERROR - {e}")


async def test_mistral():
    if not MISTRAL_KEY:
        print("MISTRAL: No API key found")
        return
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                "https://api.mistral.ai/v1/chat/completions",
                headers={"Authorization": f"Bearer {MISTRAL_KEY}"},
                json={
                    "model": "mistral-small-latest",
                    "messages": [{"role": "user", "content": PROMPT}],
                    "temperature": 0.1,
                    "max_tokens": 200,
                }
            )
            if resp.status_code == 200:
                data = resp.json()
                text = data["choices"][0]["message"]["content"]
                print(f"MISTRAL: OK - {text[:100]}")
            else:
                print(f"MISTRAL: HTTP {resp.status_code} - {resp.text[:200]}")
    except Exception as e:
        print(f"MISTRAL: ERROR - {e}")


async def main():
    await asyncio.gather(test_gemini(), test_openrouter(), test_mistral())

asyncio.run(main())
