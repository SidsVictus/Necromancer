"""necromancer serve: the API and the site in one process."""
from __future__ import annotations

import os

import typer


def register(app: typer.Typer) -> None:
    @app.command("serve")
    def serve(
        host: str = typer.Option(None, help="Address to listen on (default: API_HOST, 127.0.0.1)."),
        port: int = typer.Option(None, help="Port (default: API_PORT, 8000)."),
        reload: bool = typer.Option(False, "--reload", help="Restart on code changes (development)."),
        no_site: bool = typer.Option(False, "--no-site", help="Serve the API only, not the static site."),
    ) -> None:
        """Run the API, and the site from FRONTEND_DIR, with uvicorn."""
        import uvicorn

        from necromancer.config import settings
        from necromancer.db.session import init_db

        init_db()
        if no_site:
            os.environ["NECRO_NO_SITE"] = "1"  # read by create_app, also in the reload worker
        uvicorn.run(
            "necromancer.api.app:create_app",
            factory=True,
            host=host or settings.api_host,
            port=port or settings.api_port,
            reload=reload,
            proxy_headers=False,   # TRUST_PROXY decides what to believe, in the app
            server_header=False,
            log_level=settings.log_level.lower(),
            access_log=False,      # the app writes its own, without addresses
        )
