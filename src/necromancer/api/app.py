"""The FastAPI app: ``create_app()`` builds the API and, when the folder
exists, serves the static site beside it."""
from __future__ import annotations

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from loguru import logger
from starlette.middleware.cors import CORSMiddleware

from necromancer import __version__
from necromancer.api import errors
from necromancer.api.context import AppContext
from necromancer.api.errors import ApiError
from necromancer.api.middleware import Guard, Limits
from necromancer.api.net import trusted_hops
from necromancer.api.ratelimit import RateLimiter
from necromancer.api.responses import cached_json
from necromancer.api.routes import admin, auth as auth_routes, contrib, read
from necromancer.api.site import mount_site, resolve_site_dir

DESCRIPTION = """Necromancer finds good GitHub projects that nobody looks at.

Coding agents: before writing a tool from scratch, ask
`GET /api/search?q=<the problem in plain words>` whether a finished one exists.
Every answer is JSON; errors are `{"error": {"code", "message"}}`.
"""


def quiet_telemetry() -> dict:
    """Keyword arguments that switch off FastAPI's built-in OpenTelemetry.

    Newer FastAPI versions instrument every request as soon as any
    OpenTelemetry provider exists in the process, and ChromaDB brings one.
    We do not export telemetry anywhere, and with some version pairs that
    instrumentation fails on every request. Older versions have no such
    argument, so it is only passed when it exists.
    """
    import inspect

    if "telemetry" in inspect.signature(FastAPI.__init__).parameters:
        return {"telemetry": {"tracing": False, "metrics": False, "logs": False}}
    return {}


def create_app(settings=None, *, session_factory=None, clock=None, github_transport=None,
               serve_site: bool | None = None, rate_clock=None) -> FastAPI:
    """Build the app. Arguments other than ``settings`` exist for tests."""
    if settings is None:
        from necromancer.config import settings as global_settings

        settings = global_settings
    own_db = session_factory is None
    if own_db:
        from necromancer.db.session import SessionLocal

        session_factory = SessionLocal
    if serve_site is None:
        serve_site = os.environ.get("NECRO_NO_SITE", "") not in ("1", "true", "yes")

    ctx = AppContext(settings=settings, session_factory=session_factory, github_transport=github_transport)
    if clock is not None:
        ctx.clock = clock

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if own_db:
            from fastapi.concurrency import run_in_threadpool

            from necromancer.db.session import init_db

            await run_in_threadpool(init_db)
            if os.environ.get("NECRO_NO_WARM", "") not in ("1", "true", "yes"):
                # Load the embedding model in the background, so the first
                # visitor's search does not wait ten seconds for it.
                import threading

                def _warm():
                    try:
                        from necromancer.api import services

                        services.call("search", "warm")
                    except Exception as exc:  # search simply stays cold
                        logger.warning("Could not warm the search model: {}", type(exc).__name__)

                threading.Thread(target=_warm, name="necro-warm", daemon=True).start()
        logger.info("Necromancer API {} ready (contributions {})", __version__,
                    "on" if ctx.contributions_enabled else "off")
        yield

    app = FastAPI(
        **quiet_telemetry(),
        title="Necromancer",
        version=__version__,
        description=DESCRIPTION,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.state.ctx = ctx
    errors.install(app)

    app.include_router(read.router)
    app.include_router(auth_routes.router)
    if ctx.dev_login_enabled and settings.session_secret:
        app.include_router(auth_routes.dev_router())
    elif settings.dev_login:
        logger.warning("DEV_LOGIN is set but stays off: it needs ENV=development, stated, and a SESSION_SECRET")
    app.include_router(contrib.router)
    app.include_router(admin.router)

    @app.get("/api", summary="What this API offers", tags=["meta"])
    def index(request: Request):
        endpoints = [
            {"method": method.upper(), "path": path, "summary": op.get("summary", "")}
            for path, ops in request.app.openapi().get("paths", {}).items()
            for method, op in ops.items()
        ]
        return cached_json(request, {
            "name": "Necromancer",
            "version": __version__,
            "docs": "/api/docs",
            "openapi": "/api/openapi.json",
            "find_existing": {
                "method": "GET",
                "path": "/api/search",
                "params": {"q": "the problem, in plain words", "language": "optional", "domain": "optional",
                           "limit": "1..50, default 10"},
                "hint": "Ask this before writing a tool from scratch.",
            },
            "contributions": "on" if ctx.contributions_enabled else "off",
            "endpoints": endpoints,
        }, 300)

    @app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
    def api_not_found(rest: str):
        raise ApiError(404, "not_found", "There is no such API endpoint. GET /api lists them.")

    if serve_site:
        site_dir = resolve_site_dir(settings.frontend_dir)
        if site_dir is not None:
            mount_site(app, site_dir)
        else:
            logger.info("No site folder at {}; serving the API only", settings.frontend_dir)

    # Added inside out: the last one added runs first.
    app.add_middleware(
        Limits,
        limiter=RateLimiter(clock=rate_clock) if rate_clock else RateLimiter(),
        per_minute=settings.api_rate_limit_per_minute,
        search_per_minute=settings.api_search_limit_per_minute,
    )
    origins = settings.cors_origin_list
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "DELETE"],
            allow_headers=["Content-Type", "X-CSRF-Token"],
            max_age=600,
        )
    app.add_middleware(Guard, hops=trusted_hops(), hsts=ctx.secure_cookies)
    return app
