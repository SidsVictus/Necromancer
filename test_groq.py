import asyncio
from necromancer.agents.archivist import GroqProvider

async def test():
    provider = GroqProvider()
    try:
        result = await provider.classify(
            "Classify this GitHub repo as ELIGIBLE or INELIGIBLE.\n"
            "Repo: pallets/flask\n"
            "README: Flask is a lightweight WSGI web application framework.\n"
            "Dependencies: {\"flask\": \"3.0.0\"}\n"
            "Last commit: 5 days ago\n"
            "Output ONLY a JSON object: {\"eligibility\": \"ELIGIBLE|INELIGIBLE\", \"reason\": \"...\"}"
        )
        print("Groq works!", result)
    except Exception as e:
        print("Groq failed:", type(e).__name__, str(e)[:200])
    finally:
        await provider.close()

asyncio.run(test())
