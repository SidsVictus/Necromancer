"""Talking to GitHub from inside a web request: the OAuth exchange and the
project lookup. Every call has a short timeout and nothing here sleeps."""
from __future__ import annotations

from urllib.parse import urlencode

import httpx
from loguru import logger

from necromancer.api.context import AppContext
from necromancer.api.errors import ApiError
from necromancer.github.client import GitHubClient, RateLimitError, TokenRejectedError

AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
TOKEN_URL = "https://github.com/login/oauth/access_token"
HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
           "User-Agent": "necromancer-api"}
LOOKUP_TTL = 600
LOOKUP_CACHE_MAX = 500
#: How much of a README a lookup keeps (in the cache, and in the pool row a
#: new project gets). A README can be megabytes; the page shows the first 2,000 characters.
LOOKUP_README_MAX = 20_000


# ---------------------------------------------------------------------------
# OAuth web flow
# ---------------------------------------------------------------------------

def authorize_url(ctx: AppContext, state: str) -> str:
    # No scope at all: GitHub then grants read access to public profile data only.
    query = urlencode({
        "client_id": ctx.settings.github_oauth_client_id,
        "redirect_uri": f"{ctx.base_url}/api/auth/callback",
        "state": state,
        "allow_signup": "true",
    })
    return f"{AUTHORIZE_URL}?{query}"


async def exchange_code(ctx: AppContext, code: str) -> dict:
    """Code -> the public profile. The access token is used once and dropped."""
    failed = ApiError(502, "github_failed", "GitHub did not complete the sign-in. Try again.")
    async with httpx.AsyncClient(timeout=15, transport=ctx.github_transport) as client:
        try:
            resp = await client.post(TOKEN_URL, headers={"Accept": "application/json"}, data={
                "client_id": ctx.settings.github_oauth_client_id,
                "client_secret": ctx.settings.github_oauth_client_secret,
                "code": code,
                "redirect_uri": f"{ctx.base_url}/api/auth/callback",
            })
            token = resp.json().get("access_token") if resp.status_code == 200 else None
            if not token:
                logger.warning("OAuth code exchange refused by GitHub (HTTP {})", resp.status_code)
                raise failed
            user_resp = await client.get(f"{ctx.settings.github_api_base}/user",
                                         headers={**HEADERS, "Authorization": f"Bearer {token}"})
        except httpx.HTTPError:
            logger.warning("OAuth exchange could not reach GitHub")
            raise failed from None
        finally:
            token = None  # noqa: F841 - never kept
    if user_resp.status_code != 200:
        raise failed
    profile = user_resp.json()
    if not isinstance(profile, dict) or not profile.get("id") or not profile.get("login"):
        raise failed
    return {
        "github_id": int(profile["id"]),
        "login": str(profile["login"])[:100],
        "avatar_url": (profile.get("avatar_url") or None),
        "created_at": profile.get("created_at"),
    }


# ---------------------------------------------------------------------------
# Project lookup with the server's token
# ---------------------------------------------------------------------------

def lookup_client(ctx: AppContext) -> GitHubClient:
    """The project's GitHub client, made fit for a web request: no sleeping
    through rate limits, no retries, a short timeout."""
    client = GitHubClient(max_wait=0, max_retries=0, transport=ctx.github_transport,
                          tokens=ctx.settings.github_token_list)
    client.client.timeout = httpx.Timeout(10.0)
    return client


async def fetch_repo(ctx: AppContext, owner: str, name: str) -> dict:
    """GitHub's repository object plus ``_readme``, cached briefly. Raises ApiError."""
    key = f"{owner}/{name}".lower()
    now = ctx.epoch()
    hit = ctx.lookup_cache.get(key)
    if hit and hit[0] > now:
        if hit[1] == "missing":
            raise ApiError(404, "not_found", "GitHub has never heard of that one. Check the spelling.")
        return hit[1]

    tokens = ctx.settings.github_token_list
    if not tokens:
        raise ApiError(503, "lookup_unavailable", "Looking projects up is not set up on this server.")
    client = lookup_client(ctx)
    try:
        try:
            meta = await client.get_repo(owner, name)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (404, 451):
                _remember(ctx, key, "missing", now)
                raise ApiError(404, "not_found", "GitHub has never heard of that one. Check the spelling.") from None
            raise ApiError(502, "github_failed", "GitHub answered oddly. Try again in a minute.") from None
        if not isinstance(meta, dict) or "id" not in meta or meta.get("private"):
            _remember(ctx, key, "missing", now)
            raise ApiError(404, "not_found", "GitHub has never heard of that one. Check the spelling.")
        try:
            readme = await client.get_readme(meta["owner"]["login"], meta["name"]) or ""
            meta["_readme"] = readme[:LOOKUP_README_MAX]
        except (httpx.HTTPStatusError, KeyError, TypeError):
            meta["_readme"] = ""
    except (RateLimitError, TokenRejectedError):
        raise ApiError(503, "github_busy", "GitHub is rationing us right now. Try again in a few minutes.",
                       {"Retry-After": "120"}) from None
    except httpx.HTTPError:
        raise ApiError(503, "github_unreachable", "Could not reach GitHub just now. Try again in a minute.") from None
    finally:
        await client.close()
    _remember(ctx, key, meta, now)
    canonical = str(meta.get("full_name", "")).lower()
    if canonical and canonical != key:
        _remember(ctx, canonical, meta, now)
    return meta


def _remember(ctx: AppContext, key: str, value, now: float) -> None:
    with ctx.lock:
        # Expired entries go every time, not only when the cache is full: they
        # would otherwise sit in memory, READMEs and all, until 'full' came.
        for k, (exp, _) in list(ctx.lookup_cache.items()):
            if exp <= now:
                del ctx.lookup_cache[k]
        ctx.lookup_cache.pop(key, None)
        while len(ctx.lookup_cache) >= LOOKUP_CACHE_MAX:
            ctx.lookup_cache.pop(next(iter(ctx.lookup_cache)))  # the oldest still there
        ctx.lookup_cache[key] = (now + LOOKUP_TTL, value)
