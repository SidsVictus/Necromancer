"""What every handler needs, hung on ``app.state.ctx``."""
from __future__ import annotations

import os
import threading
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlsplit

from fastapi import Request
from sqlalchemy.orm import Session, sessionmaker

from necromancer.contrib.service import ContribConfig


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower() if parts.scheme and parts.netloc else ""


def maintainer_logins_from_env() -> frozenset[str]:
    """``NECRO_MAINTAINERS``: comma-separated GitHub logins made maintainers when they sign in."""
    raw = os.environ.get("NECRO_MAINTAINERS", "")
    return frozenset(p.strip().lower() for p in raw.split(",") if p.strip())


@dataclass
class AppContext:
    settings: object
    session_factory: sessionmaker
    clock: Callable[[], datetime] = utc_now
    github_transport: object | None = None   # an httpx transport; tests pass a MockTransport
    maintainer_logins: frozenset[str] = field(default_factory=maintainer_logins_from_env)
    used_states: dict[str, float] = field(default_factory=dict)
    lookup_cache: dict[str, tuple[float, object]] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    @property
    def contrib(self) -> ContribConfig:
        return ContribConfig.from_settings(self.settings)

    @property
    def oauth_configured(self) -> bool:
        s = self.settings
        return bool(s.github_oauth_client_id and s.github_oauth_client_secret)

    @property
    def dev_login_enabled(self) -> bool:
        # ENV has to say "development" in so many words. The setting's default
        # is also "development", so a server where nobody set ENV would
        # otherwise hand out made-up accounts (maintainers included) to anyone
        # who found DEV_LOGIN left on. Unset counts as production.
        s = self.settings
        stated = "env" in getattr(s, "model_fields_set", ())
        return bool(s.dev_login) and stated and s.env == "development"

    @property
    def contributions_enabled(self) -> bool:
        # Like Settings.contributions_enabled, but dev login only counts in development.
        return bool(self.settings.session_secret) and (self.oauth_configured or self.dev_login_enabled)

    @property
    def account_link_key(self) -> str:
        """Keys the marker a deleted account leaves behind (contrib.service.tombstone_id).
        ``ACCOUNT_LINK_SECRET`` when set, so the session secret can be changed
        without forgetting who came back; otherwise the session secret."""
        s = self.settings
        return str(getattr(s, "account_link_secret", "") or s.session_secret or "")

    @property
    def base_url(self) -> str:
        return str(self.settings.public_base_url).rstrip("/")

    @property
    def secure_cookies(self) -> bool:
        return self.base_url.lower().startswith("https://")

    def allowed_origins(self) -> set[str]:
        out = {o.rstrip("/").lower() for o in self.settings.cors_origin_list}
        own = origin_of(self.base_url)
        if own:
            out.add(own)
        return out

    def epoch(self) -> float:
        return (self.clock() - datetime(1970, 1, 1)).total_seconds()

    @contextmanager
    def db(self):
        """A session that commits when the block ends cleanly."""
        session: Session = self.session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()


def ctx_of(request: Request) -> AppContext:
    return request.app.state.ctx
