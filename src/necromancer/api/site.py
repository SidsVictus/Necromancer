"""Serving the static site from the same process, so one command is the whole product."""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI
from starlette.responses import Response
from starlette.staticfiles import StaticFiles

PROJECT_ROOT = Path(__file__).resolve().parents[3]

#: Served instead of the static file: tells the site to use this server's API.
CONFIG_JS = 'window.NECRO_CONFIG = Object.assign(window.NECRO_CONFIG || {}, { api: "/api" });\n'


def resolve_site_dir(path) -> Path | None:
    p = Path(path)
    for candidate in (p, PROJECT_ROOT / p) if not p.is_absolute() else (p,):
        if (candidate / "index.html").is_file():
            return candidate.resolve()
    return None


class SiteFiles(StaticFiles):
    """StaticFiles that never serves dotfiles and keeps HTML from being cached for long."""

    def file_response(self, full_path, stat_result, scope, status_code=200):
        resp = super().file_response(full_path, stat_result, scope, status_code)
        name = str(full_path).lower()
        resp.headers["Cache-Control"] = "no-cache" if name.endswith(".html") else "public, max-age=300"
        return resp

    async def get_response(self, path: str, scope):
        if any(part.startswith(".") for part in Path(path).parts):
            path = "__hidden__"  # falls through to 404.html
        return await super().get_response(path, scope)


#: The parked pages (not linked from the site) live beside the site folder.
PARKED_DIR = PROJECT_ROOT / "FRONTEND-PARKED"


def parked_wanted() -> bool:
    """``NECRO_PARKED=1`` serves the parked pages too. Off unless asked for."""
    return os.environ.get("NECRO_PARKED", "").strip().lower() in ("1", "true", "yes")


def mount_parked(app: FastAPI, site_dir: Path, parked_dir: Path = PARKED_DIR) -> bool:
    """Serve the parked pages under /FRONTEND-PARKED/ and the site again under
    /FRONTEND/, so their relative links (../../FRONTEND/css/...) work unchanged
    and they share an origin with the API, which the session cookie needs."""
    if not parked_dir.is_dir():
        return False
    app.mount("/FRONTEND-PARKED", SiteFiles(directory=str(parked_dir), html=True), name="parked")
    app.mount("/FRONTEND", SiteFiles(directory=str(site_dir), html=True), name="site-for-parked")
    return True


def mount_site(app: FastAPI, site_dir: Path, *, parked: bool | None = None) -> None:
    @app.get("/js/config.js", include_in_schema=False)
    def config_js():
        return Response(CONFIG_JS, media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    # Before the catch-all "/" mount, or it would swallow these paths.
    if parked if parked is not None else parked_wanted():
        mount_parked(app, site_dir)
    app.mount("/", SiteFiles(directory=str(site_dir), html=True), name="site")
