"""The public read API: health, ledger, domains, feed, repos and search."""
from __future__ import annotations

import re
import time
from datetime import date

from fastapi import APIRouter, Query, Request
from loguru import logger
from sqlalchemy import func, select

from necromancer import __version__
from necromancer.api import services
from necromancer.api.context import ctx_of
from necromancer.api.errors import ApiError
from necromancer.api.responses import cached_json, json_response
from necromancer.db.models import ELIGIBLE_STATUSES, Repo

router = APIRouter(prefix="/api", tags=["read"])

SLUG = r"^[a-z0-9][a-z0-9-]{0,99}$"
OWNER = r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$"
NAME = r"^[A-Za-z0-9._-]{1,100}$"
LANGUAGE = r"^[A-Za-z0-9+#. -]{1,40}$"
DATE = r"^\d{4}-\d{2}-\d{2}$"
HEALTH_TTL = 15.0


@router.get("/health", summary="Is the server up, and how much is in the pool")
def health(request: Request):
    """Cheap by design: two counts, cached for a few seconds. Never touches the model."""
    app_state = request.app.state
    cached = getattr(app_state, "health_cache", None)
    now = time.monotonic()
    if cached and now - cached[0] < HEALTH_TTL:
        return json_response(cached[1])
    ctx = ctx_of(request)
    try:
        with ctx.db() as s:
            total = s.scalar(select(func.count()).select_from(Repo)) or 0
            eligible = s.scalar(
                select(func.count()).select_from(Repo).where(Repo.status.in_([st.value for st in ELIGIBLE_STATUSES]))
            ) or 0
            newest = s.scalar(select(func.max(Repo.updated_at)))
    except Exception as exc:  # noqa: BLE001 - health must answer, not crash
        logger.warning("Health check could not read the database: {}", type(exc).__name__)
        return json_response({"ok": False, "version": __version__, "generated": None, "repos": None, "eligible": None},
                             status=503)
    body = {
        "ok": True,
        "version": __version__,
        "generated": newest.strftime("%Y-%m-%dT%H:%M:%SZ") if newest else None,
        "repos": total,
        "eligible": eligible,
    }
    app_state.health_cache = (now, body)
    return json_response(body)


@router.get("/stats", summary="The ledger: what the pool holds")
def stats(request: Request):
    return cached_json(request, services.call("shape", "get_stats"), 300)


@router.get("/domains", summary="Every domain found in the data")
def domains(request: Request):
    return cached_json(request, {"domains": services.call("shape", "list_domains")}, 300)


@router.get("/domains/{slug}", summary="One domain and its projects, best made first")
def domain(request: Request, slug: str, limit: int = Query(24, ge=1, le=100), offset: int = Query(0, ge=0, le=100000)):
    if not _matches(SLUG, slug):
        raise ApiError(400, "bad_slug", "That is not a domain name.")
    found = next((d for d in services.call("shape", "list_domains") if d.get("id") == slug), None)
    if found is None:
        raise ApiError(404, "not_found", "No domain by that name.")
    repos, total = services.call("shape", "domain_repos", slug, limit=limit, offset=offset)
    return cached_json(request, {"domain": found, "repos": repos, "total": total}, 300)


@router.get("/feed", summary="The daily picks for a day (today by default)")
def feed(request: Request, date_: str | None = Query(None, alias="date", max_length=10)):
    day = None
    if date_:
        try:
            if not _matches(DATE, date_):
                raise ValueError
            day = date.fromisoformat(date_)
        except ValueError:
            raise ApiError(400, "bad_date", "Give the date as YYYY-MM-DD.") from None
    data = services.call("shape", "get_feed", day)
    if not data:
        raise ApiError(404, "not_found", "Nothing was picked on or before that day.")
    return cached_json(request, data, 300)


@router.get("/repos/{owner}/{name}", summary="One project and a few like it")
def repo(request: Request, owner: str, name: str):
    if not (_matches(OWNER, owner) and _matches(NAME, name)):
        raise ApiError(400, "bad_repo", "Give a project as owner/name.")
    full_name = f"{owner}/{name}"
    data = services.call("shape", "get_repo", full_name)
    if not data:
        raise ApiError(404, "not_found", "That project is not in the pool.")
    try:
        similar = services.call("search", "similar_repos", data.get("full_name") or full_name, limit=6)
    except ApiError:
        similar = []
    except Exception as exc:  # noqa: BLE001 - the page still works without neighbours
        logger.warning("similar_repos failed: {}", type(exc).__name__)
        similar = []
    return cached_json(request, {"repo": data, "similar": similar or []}, 300)


@router.get("/search", summary="Find an existing project for a problem, in plain words")
def search(
    request: Request,
    q: str = Query(..., min_length=1, max_length=200, description="What you need, in plain words"),
    language: str | None = Query(None, max_length=40),
    domain: str | None = Query(None, max_length=100),
    limit: int = Query(10, ge=1, le=50),
):
    """Semantic search over eligible projects. Coding agents: ask this before
    writing a tool from scratch; ``why`` says what matched."""
    query = " ".join(q.split())
    if not query:
        raise ApiError(400, "empty_query", "Say what you are looking for.")
    if language is not None and not _matches(LANGUAGE, language):
        raise ApiError(400, "bad_language", "That is not a language name.")
    if domain is not None and not _matches(SLUG, domain):
        raise ApiError(400, "bad_slug", "That is not a domain name.")
    started = time.perf_counter()
    results = services.call("search", "search_repos", query, language=language or None, domain=domain or None,
                            limit=limit) or []
    took = round((time.perf_counter() - started) * 1000)
    return cached_json(request, {"query": query, "count": len(results), "took_ms": took, "results": results}, 60)


def _matches(pattern: str, value: str) -> bool:
    return re.fullmatch(pattern.strip("^$"), value) is not None
