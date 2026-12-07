"""Contributions, the second look, medals, and a person's own account."""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Query, Request
from fastapi.concurrency import run_in_threadpool
from itsdangerous import BadSignature, URLSafeSerializer
from pydantic import BaseModel, Field

from necromancer.api import auth
from necromancer.api.context import AppContext, ctx_of
from necromancer.api.errors import ApiError
from necromancer.api.github import fetch_repo
from necromancer.api.responses import cached_json, json_response
from necromancer.contrib import medals, rules, service
from necromancer.contrib.rules import RuleError

router = APIRouter(prefix="/api", tags=["contributions"])
ON = [Depends(auth.contributions_on)]
WRITE = [Depends(auth.contributions_on), Depends(auth.csrf_protect)]
TICKET_MAX_AGE = 2 * 3600


def _as_user(ctx: AppContext, request: Request, fn):
    """Open a session, load the signed-in person, run ``fn(session, user)``, commit."""
    with ctx.db() as s:
        user = auth.load_user(request, s, ctx)
        return fn(s, user)


# ---------------------------------------------------------------------------
# Me
# ---------------------------------------------------------------------------

@router.get("/me", summary="Who is signed in, their counts, medals and allowance")
def me(request: Request):
    ctx = ctx_of(request)
    if not ctx.contributions_enabled:
        return json_response({"contributions_enabled": False, "signed_in": False,
                              "message": "contributions are switched off"})
    with ctx.db() as s:
        user = auth.load_user(request, s, ctx, required=False)
        if user is None:
            body = {
                "contributions_enabled": True,
                "signed_in": False,
                "sign_in": {"github": ctx.oauth_configured, "dev": ctx.dev_login_enabled,
                            "url": "/api/auth/login" if ctx.oauth_configured else None},
                "terms": {"current": ctx.contrib.terms_version, "accepted": False},
            }
        else:
            body = {"contributions_enabled": True, "signed_in": True,
                    **service.user_summary(s, user, ctx.contrib, ctx.clock())}
    token, is_new = auth.csrf_token_for(request, ctx)
    resp = json_response({**body, "csrf_token": token})
    if is_new:
        auth.set_csrf_cookie(resp, ctx, token)
    return resp


class TermsIn(BaseModel):
    version: str = Field(..., min_length=1, max_length=20)


@router.post("/me/terms", summary="Accept the current house rules", dependencies=WRITE)
def accept_terms(request: Request, body: TermsIn):
    ctx = ctx_of(request)

    def run(s, user):
        service.accept_terms(user, body.version, ctx.contrib, ctx.clock())
        return {"ok": True, "accepted_version": body.version}

    return json_response(_as_user(ctx, request, run))


@router.get("/me/export", summary="Everything we hold about you, as JSON")
def export_me(request: Request):
    ctx = ctx_of(request)
    data = _as_user(ctx, request, lambda s, user: service.export_user(s, user))
    return json_response(data, headers={"Content-Disposition": 'attachment; filename="necromancer-my-data.json"'})


@router.delete("/me", summary="Delete your account; your labels stay, anonymised",
               dependencies=[Depends(auth.csrf_protect)])
def delete_me(request: Request):
    ctx = ctx_of(request)
    data = _as_user(ctx, request, lambda s, user: service.delete_user(
        s, user, ctx.clock(), tombstone_key=ctx.account_link_key))
    resp = json_response(data)
    auth.clear_session(resp, ctx)
    return resp


# ---------------------------------------------------------------------------
# Finding and raising
# ---------------------------------------------------------------------------

def _stored_meta(s, owner: str, name: str) -> dict | None:
    """A GitHub-shaped object built from our own row, for when GitHub is unreachable."""
    import json as _json

    from sqlalchemy import func

    from necromancer.db.models import Repo

    row = s.query(Repo).filter(func.lower(Repo.full_name) == f"{owner}/{name}".lower()).first()
    if row is None:
        return None
    try:
        topics = _json.loads(row.topics) if row.topics else []
    except ValueError:
        topics = []
    return {
        "id": row.github_id,
        "full_name": row.full_name,
        "description": row.description,
        "language": row.language,
        "stargazers_count": row.stars,
        "license": {"spdx_id": row.license} if row.license else None,
        "topics": topics if isinstance(topics, list) else [],
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "pushed_at": row.pushed_at.isoformat() if row.pushed_at else None,
        "archived": bool(row.archived),
        "fork": bool(row.is_fork),
        "size": row.size_kb or 1,
        "_readme": row.readme or "",
    }


@router.get("/lookup", summary="Check a project before marking it", dependencies=ON)
async def lookup(request: Request, repo: str = Query(..., min_length=1, max_length=300)):
    ctx = ctx_of(request)
    owner, name = rules.parse_repo_ref(repo)
    login = await run_in_threadpool(_as_user, ctx, request, lambda s, user: user.login)
    try:
        meta = await fetch_repo(ctx, owner, name)
    except ApiError as exc:
        if exc.status not in (502, 503):
            raise
        # GitHub cannot be asked right now. A project we already hold can
        # still be shown from our own copy; anything else has to wait.
        meta = await run_in_threadpool(_as_user, ctx, request, lambda s, user: _stored_meta(s, owner, name))
        if meta is None:
            raise
    facts = service.facts_from_meta(meta)
    reason = rules.refusal_reason(meta, ctx.contrib.max_stars)

    def pool(s, user):
        return service.pool_info(s, facts["full_name"], int(meta["id"]), user)

    info = await run_in_threadpool(_as_user, ctx, request, pool)
    return json_response({
        "repo": facts,
        "allowed": reason is None,
        "refusal": {"code": reason[0], "message": reason[1]} if reason else None,
        "pool": info,
        "own": rules.owns_repo(login, facts["full_name"]),
    }, headers={"Cache-Control": "private, max-age=60"})


class ItemIn(BaseModel):
    repo: str = Field(..., min_length=1, max_length=300)
    label: str = Field(..., min_length=1, max_length=20)
    note: str | None = Field(None, max_length=4000)
    is_owner: bool = False


class BatchIn(BaseModel):
    items: list[ItemIn] = Field(..., max_length=200)


@router.post("/contributions", summary="Raise a batch of labelled projects", dependencies=WRITE)
async def contribute(request: Request, body: BatchIn | list[ItemIn] = Body(...)):
    ctx = ctx_of(request)
    items = [i.model_dump() for i in (body.items if isinstance(body, BatchIn) else body)]
    if len(items) > rules.MAX_BATCH:
        raise RuleError("batch_too_big", f"At most {rules.MAX_BATCH} projects at a time.")

    def prepare(s, user):
        # Refuse early, before asking GitHub about anything.
        service.check_can_contribute(user, ctx.contrib, ctx.clock())
        limit, left = service.labels_left_today(s, user, ctx.contrib, ctx.clock())
        return service.needs_metadata(s, [i["repo"] for i in items]), limit, left

    missing, limit, left = await run_in_threadpool(_as_user, ctx, request, prepare)
    metas: dict = {}
    # Never ask GitHub about more projects than today's allowance could still
    # accept: the rest would be refused anyway, and each question spends the
    # server's own GitHub quota.
    for owner, name in missing[left:]:
        metas[f"{owner}/{name}".lower()] = RuleError(
            "daily_limit",
            f"That is today's {limit}. More tomorrow." if left == 0
            else f"Only {left} left of today's {limit}, so this one was not checked. Send it again later.",
        )
    for owner, name in missing[:left]:
        try:
            metas[f"{owner}/{name}".lower()] = await fetch_repo(ctx, owner, name)
        except ApiError as exc:
            metas[f"{owner}/{name}".lower()] = RuleError(exc.code, exc.message)

    result = await run_in_threadpool(
        _as_user, ctx, request, lambda s, user: service.submit_batch(s, user, items, metas, ctx.contrib, ctx.clock())
    )
    return json_response(result)


@router.get("/contributions/mine", summary="Your labels and where each one stands", dependencies=ON)
def mine(request: Request, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0, le=100000)):
    ctx = ctx_of(request)
    rows, total = _as_user(ctx, request, lambda s, user: service.my_contributions(s, user, limit, offset))
    return json_response({"contributions": rows, "total": total, "limit": limit, "offset": offset})


# ---------------------------------------------------------------------------
# The second look
# ---------------------------------------------------------------------------

def _ticket_serializer(ctx: AppContext) -> URLSafeSerializer:
    return URLSafeSerializer(ctx.settings.session_secret, salt="necro-review")


@router.get("/review/next", summary="A project someone else labelled, without their label", dependencies=ON)
def review_next(request: Request, skip: str | None = Query(None, max_length=400,
                                                           description="Comma-separated ids to pass over")):
    ctx = ctx_of(request)
    skipped: tuple[int, ...] = ()
    if skip:
        try:
            # Ids outside what the database can hold cannot be real: drop them.
            skipped = tuple(n for n in (int(p) for p in skip.split(",") if p.strip()) if 0 < n < 2**63)[:50]
        except ValueError:
            raise ApiError(400, "bad_skip", "skip is a comma-separated list of ids.") from None

    def run(s, user):
        item = service.next_review(s, user, ctx.contrib, ctx.clock(), skip=skipped)
        if item is None:
            return None, user.id
        return item, user.id

    item, user_id = _as_user(ctx, request, run)
    if item is None:
        return json_response({"item": None, "message": "Nothing is waiting for a second look. Come back later."})
    item["ticket"] = _ticket_serializer(ctx).dumps({"c": item["contribution_id"], "u": user_id, "t": int(ctx.epoch())})
    return json_response({"item": item})


class ReviewIn(BaseModel):
    ticket: str = Field(..., min_length=10, max_length=500)
    label: str = Field(..., min_length=1, max_length=20)
    note: str | None = Field(None, max_length=4000)


@router.post("/review", summary="Give your label for a project you were handed", dependencies=WRITE)
def review(request: Request, body: ReviewIn):
    ctx = ctx_of(request)
    bad = ApiError(400, "bad_ticket", "That look has expired or was not handed to you. Ask for the next one.")
    try:
        data = _ticket_serializer(ctx).loads(body.ticket)
    except BadSignature:
        raise bad from None
    if not isinstance(data, dict) or not (0 <= ctx.epoch() - float(data.get("t", 0)) <= TICKET_MAX_AGE):
        raise bad

    def run(s, user):
        if data.get("u") != user.id:
            raise bad
        return service.record_review(s, user, int(data["c"]), body.label, body.note, ctx.contrib, ctx.clock())

    return json_response(_as_user(ctx, request, run))


@router.get("/medals", summary="The medal ladder", dependencies=ON)
def medal_ladder(request: Request):
    return cached_json(request, {"counts": medals.COUNTS_WHAT, "ladder": [m.as_dict() for m in medals.LADDER]}, 3600)
