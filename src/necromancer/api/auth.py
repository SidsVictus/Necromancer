"""Sessions, CSRF and the signed OAuth state.

Session: an HttpOnly, SameSite=Lax cookie ``necro_session`` signed with
``SESSION_SECRET`` (itsdangerous), holding the user id, their GitHub id and a
CSRF token. Nothing else; no GitHub token is ever kept.

CSRF: every POST/PUT/PATCH/DELETE must carry an ``X-CSRF-Token`` header.
- Signed in: it must equal the token inside the session cookie. The page
  reads it from ``GET /api/me`` (``csrf_token``) or from the readable
  ``necro_csrf`` cookie. A cross-site form cannot set custom headers and a
  cross-site script cannot read either, so a forged request fails.
- Not signed in (dev login, logout): double submit, the header must equal the
  ``necro_csrf`` cookie, which ``GET /api/me`` sets.
- An ``Origin`` header, when present, must be our own site or a listed CORS
  origin.
"""
from __future__ import annotations

import hmac
import secrets
from datetime import datetime
from urllib.parse import urlsplit

from fastapi import Request, Response
from itsdangerous import BadSignature, URLSafeSerializer
from sqlalchemy.orm import Session

from necromancer.api.context import AppContext, ctx_of, origin_of
from necromancer.api.errors import ApiError
from necromancer.db.models import User

SESSION_COOKIE = "necro_session"
CSRF_COOKIE = "necro_csrf"
STATE_COOKIE = "necro_oauth"
CSRF_HEADER = "x-csrf-token"
STATE_MAX_AGE = 600
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


def _serializer(ctx: AppContext, salt: str) -> URLSafeSerializer:
    if not ctx.settings.session_secret:
        raise ApiError(503, "contributions_off", "contributions are switched off")
    return URLSafeSerializer(ctx.settings.session_secret, salt=salt)


def _cookie(response: Response, ctx: AppContext, name: str, value: str, max_age: int, *, http_only: bool = True,
            path: str = "/") -> None:
    response.set_cookie(name, value, max_age=max_age, path=path, httponly=http_only, samesite="lax",
                        secure=ctx.secure_cookies)


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------

def new_csrf() -> str:
    return secrets.token_urlsafe(24)


def issue_session(response: Response, ctx: AppContext, user, csrf: str | None = None) -> str:
    """Set the session cookies. ``user`` needs ``id`` and ``github_id``."""
    csrf = csrf or new_csrf()
    token = _serializer(ctx, "necro-session").dumps({"u": user.id, "g": user.github_id, "c": csrf, "t": int(ctx.epoch())})
    max_age = int(ctx.settings.session_days) * 86400
    _cookie(response, ctx, SESSION_COOKIE, token, max_age)
    _cookie(response, ctx, CSRF_COOKIE, csrf, max_age, http_only=False)
    return csrf


def read_session(request: Request, ctx: AppContext) -> dict | None:
    raw = request.cookies.get(SESSION_COOKIE)
    if not raw or not ctx.settings.session_secret:
        return None
    try:
        data = _serializer(ctx, "necro-session").loads(raw)
    except BadSignature:
        return None
    if not isinstance(data, dict) or not all(k in data for k in ("u", "g", "c", "t")):
        return None
    age = ctx.epoch() - float(data["t"])
    if age < -60 or age > int(ctx.settings.session_days) * 86400:
        return None
    return data


def clear_session(response: Response, ctx: AppContext) -> None:
    for name in (SESSION_COOKIE, CSRF_COOKIE):
        response.delete_cookie(name, path="/", secure=ctx.secure_cookies, httponly=name == SESSION_COOKIE,
                               samesite="lax")


def csrf_token_for(request: Request, ctx: AppContext) -> tuple[str, bool]:
    """(the token the page must echo back, whether the cookie needs setting)."""
    session = read_session(request, ctx)
    if session:
        return session["c"], False
    token = request.cookies.get(CSRF_COOKIE)
    if token and len(token) >= 20:
        return token, False
    return new_csrf(), True


def set_csrf_cookie(response: Response, ctx: AppContext, token: str) -> None:
    _cookie(response, ctx, CSRF_COOKIE, token, 86400, http_only=False)


async def csrf_protect(request: Request) -> None:
    """Dependency for every state-changing route."""
    if request.method not in UNSAFE:
        return
    ctx = ctx_of(request)
    origin = request.headers.get("origin")
    if origin:
        own = origin_of(str(request.base_url))
        if origin.rstrip("/").lower() not in ctx.allowed_origins() | {own}:
            raise ApiError(403, "bad_origin", "Requests from other sites are refused.")
    sent = request.headers.get(CSRF_HEADER, "")
    session = read_session(request, ctx)
    expected = session["c"] if session else request.cookies.get(CSRF_COOKIE, "")
    if not sent or not expected or not hmac.compare_digest(sent.encode(), str(expected).encode()):
        raise ApiError(403, "csrf", "Missing or wrong X-CSRF-Token header. Take csrf_token from GET /api/me.")


async def contributions_on(request: Request) -> None:
    """Dependency for every contribution route."""
    if not ctx_of(request).contributions_enabled:
        raise ApiError(503, "contributions_off", "contributions are switched off")


def load_user(request: Request, session: Session, ctx: AppContext, *, required: bool = True) -> User | None:
    data = read_session(request, ctx)
    user = session.get(User, int(data["u"])) if data else None
    if user is not None and user.created_at is not None:
        # A session older than the account belongs to an account that was
        # deleted and has since come back on the same row: it stays dead.
        started = (user.created_at - datetime(1970, 1, 1)).total_seconds()
        if float(data["t"]) < started - 1:
            user = None
    if user is None or user.github_id != data["g"]:
        if required:
            raise ApiError(401, "not_signed_in", "Sign in with GitHub first.")
        return None
    if user.is_banned:
        raise ApiError(403, "banned", "This account is not allowed to contribute.")
    if user.is_maintainer and not ctx.dev_login_enabled and user.login.lower() not in ctx.maintainer_logins:
        # Taken off NECRO_MAINTAINERS: the rights go with the name, at once.
        # (With dev login on, a maintainer can be made by hand, so the list is not the only source.)
        user.is_maintainer = False
    now = ctx.clock()
    if user.last_seen_at is None or (now - user.last_seen_at).total_seconds() > 3600:
        user.last_seen_at = now
    return user


# ---------------------------------------------------------------------------
# OAuth state and the "next" address
# ---------------------------------------------------------------------------

def safe_next(value: str | None, ctx: AppContext) -> str:
    """Where to send someone after sign-in: our own pages only."""
    if not value or len(value) > 300:
        return "/"
    if "\\" in value or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return "/"
    parts = urlsplit(value)
    if not parts.scheme and not parts.netloc:
        return value if value.startswith("/") and not value.startswith("//") else "/"
    if parts.scheme in ("http", "https") and origin_of(value) in ctx.allowed_origins():
        return value
    return "/"


def make_state(ctx: AppContext, next_url: str) -> tuple[str, str]:
    nonce = secrets.token_urlsafe(18)
    token = _serializer(ctx, "necro-oauth-state").dumps({"n": nonce, "next": next_url, "t": int(ctx.epoch())})
    return token, nonce


def set_state_cookie(response: Response, ctx: AppContext, nonce: str) -> None:
    _cookie(response, ctx, STATE_COOKIE, nonce, STATE_MAX_AGE, path="/api/auth")


def check_state(ctx: AppContext, token: str | None, cookie_nonce: str | None) -> str:
    """Return the safe ``next`` from a valid, fresh, unused state. Raises ApiError."""
    bad = ApiError(400, "bad_state", "That sign-in link is not valid any more. Start again.")
    if not token or not cookie_nonce:
        raise bad
    try:
        data = _serializer(ctx, "necro-oauth-state").loads(token)
    except BadSignature:
        raise bad from None
    if not isinstance(data, dict) or not hmac.compare_digest(str(data.get("n", "")), cookie_nonce):
        raise bad
    now = ctx.epoch()
    if not (-60 <= now - float(data.get("t", 0)) <= STATE_MAX_AGE):
        raise bad
    with ctx.lock:
        for n, exp in list(ctx.used_states.items()):
            if exp < now:
                del ctx.used_states[n]
        if data["n"] in ctx.used_states:
            raise bad
        ctx.used_states[data["n"]] = now + STATE_MAX_AGE + 60
    return safe_next(data.get("next"), ctx)
