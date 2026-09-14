import asyncio
import time
from dataclasses import dataclass, field
from typing import Optional
import httpx
from loguru import logger

from necromancer.config import settings


class GitHubClient:
    def __init__(self):
        self.tokens = settings.github_token_list
        if not self.tokens:
            raise ValueError("No GitHub tokens configured (GITHUB_TOKENS in .env)")
        self.token_index = 0
        self.client = httpx.AsyncClient(
            base_url=settings.github_api_base,
            timeout=30.0,
            follow_redirects=True,
            headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
        )
        # Per-endpoint rate limit tracking
        self._last_request_time: dict[str, float] = {}
        self._min_interval: dict[str, float] = {
            "/search/repositories": 2.5,  # 30 req/min org-wide for search
            "core": 0.15,  # 5000 req/hr per token = ~0.72s between requests
        }

    def _get_token(self) -> str:
        return self.tokens[self.token_index % len(self.tokens)]

    def _endpoint_key(self, path: str) -> str:
        if path.startswith("/search"):
            return "/search/repositories"
        return "core"

    async def _proactive_pace(self, path: str) -> None:
        """Sleep if we're sending requests too fast for the rate limit."""
        key = self._endpoint_key(path)
        min_gap = self._min_interval.get(key, 0.15)
        last = self._last_request_time.get(key, 0)
        elapsed = time.monotonic() - last
        if elapsed < min_gap:
            await asyncio.sleep(min_gap - elapsed)

    async def _handle_rate_limit(self, response: httpx.Response) -> bool:
        if response.status_code == 401:
            self.token_index = (self.token_index + 1) % len(self.tokens)
            logger.warning(f"Auth failed, rotating to token {self.token_index}")
            return True
        if response.status_code in (403, 429):
            retry_after = response.headers.get("Retry-After")
            reset = response.headers.get("X-RateLimit-Reset")
            if retry_after:
                wait = min(int(retry_after), 300)
            elif reset:
                wait = min(max(int(reset) - int(time.time()), 1), 300)
            else:
                wait = 60
            logger.warning(f"Rate limited (HTTP {response.status_code}), waiting {wait}s")
            await asyncio.sleep(wait)
            return True
        return False

    async def request(self, method: str, path: str, **kwargs) -> httpx.Response:
        while True:
            await self._proactive_pace(path)
            headers = kwargs.pop("headers", {})
            headers["Authorization"] = f"Bearer {self._get_token()}"
            response = await self.client.request(method, path, headers=headers, **kwargs)
            self._last_request_time[self._endpoint_key(path)] = time.monotonic()
            if await self._handle_rate_limit(response):
                continue
            response.raise_for_status()
            return response

    async def get_repo(self, owner: str, repo: str) -> dict:
        return (await self.request("GET", f"/repos/{owner}/{repo}")).json()

    async def get_readme(self, owner: str, repo: str) -> Optional[str]:
        try:
            resp = await self.request("GET", f"/repos/{owner}/{repo}/readme")
            data = resp.json()
            import base64
            return base64.b64decode(data["content"]).decode("utf-8", errors="ignore")
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return None
            raise

    async def get_file_content(self, owner: str, repo: str, path: str) -> Optional[str]:
        try:
            resp = await self.request("GET", f"/repos/{owner}/{repo}/contents/{path}")
            data = resp.json()
            import base64
            return base64.b64decode(data["content"]).decode("utf-8", errors="ignore")
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return None
            raise

    async def get_issues(self, owner: str, repo: str, per_page: int = 20) -> list[dict]:
        resp = await self.request("GET", f"/repos/{owner}/{repo}/issues",
                                  params={"state": "open", "per_page": per_page})
        return resp.json()

    async def search_repos(
        self,
        query: str,
        per_page: int = 100,
        page: int = 1,
        sort: str | None = "updated",
        order: str = "desc",
    ) -> dict:
        params: dict = {"q": query, "per_page": per_page, "page": page}
        if sort:
            params["sort"] = sort
            params["order"] = order
        resp = await self.request("GET", "/search/repositories", params=params)
        return resp.json()

    async def close(self):
        await self.client.aclose()


async def get_github_client() -> GitHubClient:
    return GitHubClient()
