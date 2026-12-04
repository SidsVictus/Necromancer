"""Google Gemini (generateContent API).

The key goes in the ``x-goog-api-key`` header, never the URL, so it cannot
end up in logs or tracebacks that print the request line. Gemini sends no
rate-limit headers on success; on a 429 it puts the wait in the body
(``RetryInfo.retryDelay``) and names the quota it hit, which tells a
per-minute pause from a spent daily allowance.
"""
from __future__ import annotations

import httpx

from necromancer.agents.providers import HTTPProvider, ProviderError
from necromancer.agents.ratelimit import parse_duration


class GeminiProvider(HTTPProvider):
    def _auth_headers(self) -> dict[str, str]:
        return {"x-goog-api-key": self.config.api_key} if self.config.api_key else {}

    def _path(self) -> str:
        return f"/models/{self.model}:generateContent"

    def _payload(self, prompt: str) -> dict:
        generation = {
            "temperature": self.config.temperature,
            "maxOutputTokens": self.config.max_tokens,
        }
        if self.config.json_mode:
            generation["responseMimeType"] = "application/json"
        return {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": generation,
        }

    def _read(self, data: dict) -> tuple[str, str | None, int | None]:
        used = (data.get("usageMetadata") or {}).get("totalTokenCount")
        candidates = data.get("candidates") or []
        if not candidates:
            blocked = (data.get("promptFeedback") or {}).get("blockReason")
            if blocked:
                raise ProviderError(self.name, f"prompt blocked ({blocked})", status=200, retryable=False)
            raise ProviderError(self.name, "no candidates in answer", status=200)
        cand = candidates[0] or {}
        parts = (cand.get("content") or {}).get("parts") or []
        # Thinking models return their reasoning as parts marked "thought".
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought"))
        return text, cand.get("finishReason"), used

    def _error_details(self, resp: httpx.Response) -> list[dict]:
        try:
            body = resp.json()
        except ValueError:
            return []
        err = body.get("error") if isinstance(body, dict) else None
        details = (err or {}).get("details") or []
        return [d for d in details if isinstance(d, dict)]

    def _retry_hint(self, resp: httpx.Response) -> float | None:
        for d in self._error_details(resp):
            if "retryDelay" in d:
                return parse_duration(d["retryDelay"])
        return super()._retry_hint(resp)

    def _park_hint(self, resp: httpx.Response) -> float | None:
        # A daily quota will not come back in a minute: park the provider so
        # the chain moves on instead of retrying all day.
        for d in self._error_details(resp):
            for v in d.get("violations") or []:
                quota = f"{v.get('quotaId', '')} {v.get('quotaMetric', '')}".lower()
                if "perday" in quota or "per_day" in quota:
                    return self.config.daily_park
        return None
