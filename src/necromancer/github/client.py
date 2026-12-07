"""GitHub REST client: search and a few single-repo lookups.

Pacing is per endpoint family. Search allows 30 calls a minute, so we space
search calls about 2.2 s apart. Rate-limit answers (403/429) are retried a few
times after the wait GitHub asks for; if the wait is too long, or the retries
run out, ``RateLimitError`` is raised so the caller can commit and stop cleanly.
"""
import asyncio
import base64
import time
from typing import Optional

import httpx
from loguru import logger

from necromancer.config import settings


class RateLimitError(RuntimeError):
    """GitHub asked us to stop for longer than we are willing to wait."""

    def __init__(self, message: str, reset_at: float | None = None):
        super().__init__(message)
        self.reset_at = reset_at  # unix time when the limit lifts, if known


TOKEN_REJECTED_MESSAGE = "GitHub token rejected: put a fresh one in .env"


class TokenRejectedError(RuntimeError):
    """Every configured token got 401. Nothing will work until it is replaced,
    so callers stop at once instead of recording a failure per repo."""

    def __init__(self, message: str = TOKEN_REJECTED_MESSAGE):
        super().__init__(message)


#: Never sleep longer than this on a single rate-limit answer. Past it we stop.
DEFAULT_MAX_WAIT = 900.0


def rate_limit_wait(response: httpx.Response, attempt: int) -> float:
    """Seconds GitHub wants us to wait before retrying this answer.

    Order follows GitHub's docs: Retry-After first, then an exhausted primary
    limit (wait to the reset), else the secondary-limit advice of at least a
    minute, growing with each retry.
    """
    headers = response.headers
    retry_after = headers.get("Retry-After")
    if retry_after:
        try:
            return max(float(retry_after), 1.0)
        except ValueError:
            pass
    if headers.get("X-RateLimit-Remaining") == "0" and headers.get("X-RateLimit-Reset"):
        try:
            return max(float(headers["X-RateLimit-Reset"]) - time.time(), 0.0) + 2.0
        except ValueError:
            pass
    return 60.0 * (2 ** attempt)


def is_rate_limited(response: httpx.Response) -> bool:
    if response.status_code == 429:
        return True
    if response.status_code != 403:
        return False
    # A plain 403 can also mean "blocked repo"; only treat it as a limit when
    # GitHub says so in the headers or the body.
    if response.headers.get("Retry-After") or response.headers.get("X-RateLimit-Remaining") == "0":
        return True
    try:
        text = response.text.lower()
    except Exception:
        return False
    return "rate limit" in text or "abuse" in text


class GitHubClient:
    def __init__(self, max_wait: float = DEFAULT_MAX_WAIT, max_retries: int = 4,
                 transport: httpx.AsyncBaseTransport | None = None, tokens: list[str] | None = None):
        self.tokens = tokens if tokens is not None else settings.github_token_list
        if not self.tokens:
            raise ValueError("No GitHub tokens configured (GITHUB_TOKENS in .env)")
        self.token_index = 0
        self.max_wait = max_wait
        self.max_retries = max_retries
        self.client = httpx.AsyncClient(
            base_url=settings.github_api_base,
            timeout=30.0,
            follow_redirects=True,
            transport=transport,
            headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
        )
        self._last_request_time: dict[str, float] = {}
        self._min_interval: dict[str, float] = {
            "search": 2.2,  # 30 searches a minute, with a little room
            "core": 0.25,
        }
        self.calls = {"search": 0, "core": 0}

    def _get_token(self) -> str:
        return self.tokens[self.token_index % len(self.tokens)]

    @staticmethod
    def _endpoint_key(path: str) -> str:
        return "search" if path.startswith("/search") else "core"

    async def _proactive_pace(self, key: str) -> None:
        gap = self._min_interval.get(key, 0.25)
        elapsed = time.monotonic() - self._last_request_time.get(key, 0.0)
        if elapsed < gap:
            await asyncio.sleep(gap - elapsed)

    async def request(self, method: str, path: str, **kwargs) -> httpx.Response:
        key = self._endpoint_key(path)
        extra_headers = kwargs.pop("headers", {}) or {}
        auth_failures = 0
        attempt = 0
        while True:
            await self._proactive_pace(key)
            headers = dict(extra_headers)
            headers["Authorization"] = f"Bearer {self._get_token()}"
            try:
                response = await self.client.request(method, path, headers=headers, **kwargs)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                self._last_request_time[key] = time.monotonic()
                if attempt >= self.max_retries:
                    raise
                attempt += 1
                logger.warning(f"GitHub {path}: {type(exc).__name__}, retry {attempt}")
                await asyncio.sleep(5 * attempt)
                continue
            self._last_request_time[key] = time.monotonic()
            self.calls[key] += 1

            if response.status_code == 401:
                auth_failures += 1
                if auth_failures >= len(self.tokens):
                    raise TokenRejectedError()
                self.token_index += 1
                logger.warning("GitHub token refused, trying the next one")
                continue
            if is_rate_limited(response):
                wait = rate_limit_wait(response, attempt)
                reset = response.headers.get("X-RateLimit-Reset")
                if attempt >= self.max_retries or wait > self.max_wait:
                    raise RateLimitError(
                        f"GitHub rate limit on {path} (HTTP {response.status_code}); "
                        f"asked to wait {wait:.0f}s",
                        reset_at=float(reset) if reset and reset.isdigit() else None,
                    )
                attempt += 1
                logger.warning(f"Rate limited on {path} (HTTP {response.status_code}), waiting {wait:.0f}s")
                await asyncio.sleep(wait)
                continue
            if response.status_code in (502, 503, 504) and attempt < self.max_retries:
                attempt += 1
                await asyncio.sleep(5 * attempt)
                continue
            # Search is nearly used up: wait for the window to roll over
            # instead of walking into a 403.
            if key == "search" and response.headers.get("X-RateLimit-Remaining") == "0":
                reset = response.headers.get("X-RateLimit-Reset")
                if reset and reset.isdigit():
                    pause = max(float(reset) - time.time(), 0.0) + 1.0
                    if pause <= 120:
                        await asyncio.sleep(pause)
            response.raise_for_status()
            return response

    async def get_repo(self, owner: str, repo: str) -> dict:
        return (await self.request("GET", f"/repos/{owner}/{repo}")).json()

    async def get_readme(self, owner: str, repo: str) -> Optional[str]:
        try:
            resp = await self.request("GET", f"/repos/{owner}/{repo}/readme")
            return base64.b64decode(resp.json()["content"]).decode("utf-8", errors="ignore")
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return None
            raise

    async def get_file_content(self, owner: str, repo: str, path: str) -> Optional[str]:
        try:
            resp = await self.request("GET", f"/repos/{owner}/{repo}/contents/{path}")
            return base64.b64decode(resp.json()["content"]).decode("utf-8", errors="ignore")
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
        sort: str | None = None,
        order: str = "desc",
    ) -> dict:
        """One page of repository search.

        No sort by default: sorting by "updated" only ever returns repos pushed
        in the last few days, which is how the old corpus lost every dormant
        project.
        """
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
