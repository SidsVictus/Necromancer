"""Plain ASGI middleware: access log, last-resort errors, security headers,
rate limits and the request size limit."""
from __future__ import annotations

import time
import traceback

import orjson
from loguru import logger
from starlette.datastructures import MutableHeaders

from necromancer.api.errors import error_body
from necromancer.api.net import client_ip, visitor_key, visitor_tag
from necromancer.api.ratelimit import RateLimiter

IP_KEY = "necro.ip"

API_CSP = "default-src 'none'; frame-ancestors 'none'"
DOCS_CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; img-src 'self' data: https:; "
    "frame-ancestors 'none'"
)
# The site has a few inline scripts and loads Google Fonts; the contribution
# page asks GitHub's API directly. Tighten when those go.
SITE_CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' data: https://fonts.gstatic.com; "
    "img-src 'self' data: https:; connect-src 'self' https://api.github.com; "
    "frame-ancestors 'none'; base-uri 'self'; form-action 'self' https://github.com"
)

SECURITY_HEADERS = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"strict-origin-when-cross-origin"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=(), interest-cohort=()"),
    (b"cross-origin-opener-policy", b"same-origin"),
)

UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


async def send_json(send, status: int, body: dict, headers: list[tuple[bytes, bytes]] | None = None) -> None:
    payload = orjson.dumps(body)
    await send({
        "type": "http.response.start",
        "status": status,
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(payload)).encode()),
            (b"cache-control", b"no-store"),
            *(headers or []),
        ],
    })
    await send({"type": "http.response.body", "body": payload})


def _csp_for(path: str) -> str:
    if path.startswith("/api/docs") or path == "/api/openapi.json":
        return DOCS_CSP
    if path == "/api" or path.startswith("/api/"):
        return API_CSP
    return SITE_CSP


class Guard:
    """Outermost layer. Works out the visitor address, adds security headers,
    turns any unhandled error into a plain 500 (the traceback goes to the
    server log only) and writes one access-log line per request.

    The log line has method, path (never the query string: OAuth codes and
    search text live there), status, time and a salted visitor tag. No
    cookies, tokens or addresses.
    """

    def __init__(self, app, *, hops: int = 0, hsts: bool = False):
        self.app = app
        self.hops = hops
        self.hsts = hsts

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        ip = client_ip(scope, self.hops)
        scope[IP_KEY] = ip
        path = scope.get("path", "")
        started = time.perf_counter()
        state = {"status": 500, "sent": False}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                state["sent"] = True
                state["status"] = message["status"]
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS:
                    if name.decode() not in headers:
                        headers.append(name.decode(), value.decode())
                if "content-security-policy" not in headers:
                    headers.append("content-security-policy", _csp_for(path))
                if self.hsts:
                    headers.append("strict-transport-security", "max-age=31536000; includeSubDomains")
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:  # noqa: BLE001 - last line of defence
            # Formatted by hand: loguru's own exception output can print local
            # variables, and those may hold tokens.
            trace = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__, limit=12))
            logger.error("Unhandled error on {} {}\n{}", scope.get("method"), path, trace)
            if not state["sent"]:
                await send_wrapper({"type": "http.response.start", "status": 500, "headers": [
                    (b"content-type", b"application/json"), (b"cache-control", b"no-store")]})
                await send({"type": "http.response.body",
                            "body": orjson.dumps(error_body("internal", "Something went wrong on our side."))})
        finally:
            took = (time.perf_counter() - started) * 1000
            logger.bind(access=True).info(
                "{} {} {} {:.0f}ms v={}", scope.get("method"), path, state["status"], took, visitor_tag(ip)
            )


class Limits:
    """Rate limits per visitor (API only) and a cap on request bodies."""

    def __init__(self, app, *, limiter: RateLimiter, per_minute: int, search_per_minute: int,
                 max_body: int = 64 * 1024, tight_paths: tuple[str, ...] = ("/api/search", "/api/lookup")):
        self.app = app
        self.limiter = limiter
        self.per_minute = per_minute
        self.search_per_minute = search_per_minute
        self.max_body = max_body
        self.tight_paths = tight_paths

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        method = scope.get("method", "GET")
        if (path == "/api" or path.startswith("/api/")) and path != "/api/health" and method != "OPTIONS":
            key = visitor_key(scope.get(IP_KEY) or "unknown")
            wait = self.limiter.hit("all", key, self.per_minute)
            if not wait and path in self.tight_paths:
                wait = self.limiter.hit("tight", key, self.search_per_minute)
            if wait:
                await send_json(
                    send, 429, error_body("rate_limited", "Too many requests. Slow down a little."),
                    [(b"retry-after", RateLimiter.retry_after(wait).encode())],
                )
                return

        if method in UNSAFE_METHODS:
            length = None
            for name, value in scope.get("headers") or ():
                if name == b"content-length":
                    try:
                        length = int(value)
                    except ValueError:
                        length = None
            if length is not None and length > self.max_body:
                await send_json(send, 413, error_body("too_large", "That request is too large."))
                return
            # Read the (small) body up front so a chunked upload cannot slip past the cap.
            chunks, total, more = [], 0, True
            while more:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                body = message.get("body", b"")
                total += len(body)
                if total > self.max_body:
                    await send_json(send, 413, error_body("too_large", "That request is too large."))
                    return
                chunks.append(body)
                more = message.get("more_body", False)
            buffered = b"".join(chunks)
            replayed = False

            async def replay():
                nonlocal replayed
                if not replayed:
                    replayed = True
                    return {"type": "http.request", "body": buffered, "more_body": False}
                return await receive()

            await self.app(scope, replay, send)
            return
        await self.app(scope, receive, send)
