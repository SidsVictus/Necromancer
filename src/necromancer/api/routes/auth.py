"""Sign-in with GitHub (OAuth web flow), sign-out, and a local dev sign-in."""
from __future__ import annotations

import hashlib
from datetime import timedelta
from types import SimpleNamespace

from fastapi import APIRouter, Depends, Query, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from starlette.responses import RedirectResponse

from necromancer.api import auth
from necromancer.api.context import AppContext, ctx_of
from necromancer.api.errors import ApiError
from necromancer.api.github import authorize_url, exchange_code
from necromancer.api.responses import json_response
from necromancer.contrib.service import parse_github_time, upsert_github_user

router = APIRouter(prefix="/api/auth", tags=["sign-in"])


def _require_oauth(ctx: AppContext) -> None:
    if not ctx.contributions_enabled:
        raise ApiError(503, "contributions_off", "contributions are switched off")
    if not ctx.oauth_configured:
        raise ApiError(503, "oauth_off", "GitHub sign-in is not set up on this server.")


def _no_store(resp):
    resp.headers["Cache-Control"] = "no-store"
    return resp


@router.get("/login", summary="Start signing in with GitHub (asks for no permissions)")
async def login(request: Request, next: str | None = Query(None, max_length=300)):
    ctx = ctx_of(request)
    _require_oauth(ctx)
    state, nonce = auth.make_state(ctx, auth.safe_next(next, ctx))
    resp = RedirectResponse(authorize_url(ctx, state), status_code=302)
    auth.set_state_cookie(resp, ctx, nonce)
    return _no_store(resp)


def _store_user(ctx: AppContext, profile: dict) -> SimpleNamespace:
    with ctx.db() as s:
        user = upsert_github_user(
            s, github_id=profile["github_id"], login=profile["login"], avatar_url=profile["avatar_url"],
            github_created_at=parse_github_time(profile["created_at"]), now=ctx.clock(),
            maintainer_logins=ctx.maintainer_logins, tombstone_key=ctx.account_link_key,
        )
        return SimpleNamespace(id=user.id, github_id=user.github_id, banned=bool(user.is_banned))


@router.get("/callback", summary="GitHub sends people back here")
async def callback(request: Request, code: str | None = Query(None, max_length=200),
                   state: str | None = Query(None, max_length=1000), error: str | None = Query(None, max_length=100)):
    ctx = ctx_of(request)
    _require_oauth(ctx)
    next_url = auth.check_state(ctx, state, request.cookies.get(auth.STATE_COOKIE))
    if error or not code:
        resp = RedirectResponse(next_url, status_code=302)  # they said no on GitHub; nothing to do
    else:
        profile = await exchange_code(ctx, code)
        user = await run_in_threadpool(_store_user, ctx, profile)
        if user.banned:
            raise ApiError(403, "banned", "This account is not allowed to contribute.")
        resp = RedirectResponse(next_url, status_code=302)
        auth.issue_session(resp, ctx, user)
    resp.delete_cookie(auth.STATE_COOKIE, path="/api/auth", secure=ctx.secure_cookies, httponly=True, samesite="lax")
    return _no_store(resp)


@router.post("/logout", summary="Sign out", dependencies=[Depends(auth.csrf_protect)])
async def logout(request: Request):
    resp = json_response({"ok": True})
    auth.clear_session(resp, ctx_of(request))
    return resp


class DevLoginIn(BaseModel):
    login: str = Field("dev-digger", pattern=r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
    maintainer: bool = False
    account_age_days: int = Field(400, ge=0, le=20000)


def dev_router() -> APIRouter:
    """Only added when DEV_LOGIN is on and ENV is development."""
    r = APIRouter(prefix="/api/auth", tags=["sign-in"])

    @r.post("/dev-login", summary="Local testing only: sign in as a made-up user",
            dependencies=[Depends(auth.contributions_on), Depends(auth.csrf_protect)])
    async def dev_login(request: Request, body: DevLoginIn | None = None):
        ctx = ctx_of(request)
        body = body or DevLoginIn()
        # Far above any real GitHub id, so a made-up user never collides with a real one.
        fake_id = 10**12 + int(hashlib.sha256(body.login.lower().encode()).hexdigest()[:8], 16)

        def store():
            with ctx.db() as s:
                user = upsert_github_user(
                    s, github_id=fake_id, login=body.login, avatar_url=None,
                    github_created_at=ctx.clock() - timedelta(days=body.account_age_days), now=ctx.clock(),
                    tombstone_key=ctx.account_link_key,
                )
                if body.maintainer:
                    user.is_maintainer = True
                if user.is_banned:
                    raise ApiError(403, "banned", "This account is not allowed to contribute.")
                return SimpleNamespace(id=user.id, github_id=user.github_id, login=user.login)

        user = await run_in_threadpool(store)
        csrf = auth.new_csrf()
        resp = json_response({"ok": True, "login": user.login, "csrf_token": csrf})
        auth.issue_session(resp, ctx, user, csrf=csrf)
        return resp

    return r
