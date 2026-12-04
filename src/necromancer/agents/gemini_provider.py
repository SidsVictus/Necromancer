import asyncio
import json
import re
import httpx
from loguru import logger
from necromancer.config import settings
from necromancer.agents.archivist import LLMProvider


class GeminiProvider(LLMProvider):
    """Google Gemini API provider. 1,500 req/day free."""

    def __init__(self, model: str = "gemini-3.6-flash"):
        self.api_key = settings.gemini_api_key
        self.model = model
        self.base_url = "https://generativelanguage.googleapis.com/v1beta"
        self.client = httpx.AsyncClient(timeout=60.0)
        self._last_request_end = 0.0
        self._min_interval = 0.5  # 120 RPM, safe under 10 RPM limit
        self._total_requests = 0
        self._total_failures = 0

    def _extract_json(self, content: str) -> dict:
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            pass
        match = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', content, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(1))
            except json.JSONDecodeError:
                pass
        match = re.search(r'\{.*?\}', content, re.DOTALL)
        if match:
            try:
                return json.loads(match.group())
            except json.JSONDecodeError:
                pass
        raise ValueError(f"Could not extract valid JSON from: {content[:200]}")

    async def classify(self, prompt: str) -> dict:
        now = asyncio.get_event_loop().time()
        wait = self._min_interval - (now - self._last_request_end)
        if wait > 0:
            await asyncio.sleep(wait)

        url = f"{self.base_url}/models/{self.model}:generateContent?key={self.api_key}"
        payload = {"contents": [{"parts": [{"text": prompt}]}]}

        for attempt in range(3):
            try:
                resp = await self.client.post(url, json=payload)
                self._last_request_end = asyncio.get_event_loop().time()

                if resp.status_code == 429:
                    wait = (attempt + 1) * 15
                    logger.warning(f"Gemini 429, waiting {wait}s")
                    await asyncio.sleep(wait)
                    continue

                if resp.status_code != 200:
                    logger.error(f"Gemini HTTP {resp.status_code}: {resp.text[:200]}")
                    if attempt < 2:
                        await asyncio.sleep(2)
                        continue
                    break

                data = resp.json()
                text = data["candidates"][0]["content"]["parts"][0]["text"]
                self._total_requests += 1
                return self._extract_json(text)

            except Exception as e:
                logger.warning(f"Gemini error (attempt {attempt+1}/3): {e}")
                if attempt < 2:
                    await asyncio.sleep(2)
                    continue

        self._total_failures += 1
        raise Exception("Gemini failed after 3 attempts")

    async def classify_batch(self, prompt: str, expected_len: int) -> list[dict]:
        raise NotImplementedError("GeminiProvider uses batch_size=1")

    def get_stats(self) -> dict:
        return {
            "total_requests": self._total_requests,
            "total_failures": self._total_failures,
        }

    async def close(self):
        await self.client.aclose()
