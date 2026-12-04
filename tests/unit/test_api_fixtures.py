"""Shared fixtures for the API tests: a temp database, a fake GitHub, fake
services and a controllable clock. Holds no tests itself."""
import base64
import json
from datetime import date, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from necromancer.api import services
from necromancer.api.app import create_app
from necromancer.config import Settings
from necromancer.db.models import Base, Repo

API = "https://api.github.com"
T0 = datetime(2026, 12, 5, 12, 0, 0)


class Clock:
    def __init__(self, now=T0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, **kw):
        self.now = self.now + timedelta(**kw)


class FakeGitHub:
    """Enough of github.com and api.github.com for sign-in and lookups."""

    def __init__(self):
        self.calls: list[str] = []
        self.codes = {"good": "gho_secret_token", "good2": "gho_other_token"}
        self.profiles = {
            "gho_secret_token": {"id": 101, "login": "alice", "avatar_url": "https://avatars.example/a",
                                 "created_at": "2015-03-01T00:00:00Z", "email": "alice@example.com"},
            "gho_other_token": {"id": 202, "login": "bob", "avatar_url": None,
                                "created_at": "2026-12-01T00:00:00Z"},
        }
        self.repos: dict[str, dict] = {}
        self.readmes: dict[str, str] = {}
        self.rate_limited = False
        self.token_posts: list[dict] = []

    def add_repo(self, full_name, *, gid, stars=12, fork=False, archived=False, size=40, private=False,
                 readme="# Hello\n\nIt does one small thing well."):
        owner, name = full_name.split("/")
        self.repos[full_name.lower()] = {
            "id": gid, "full_name": full_name, "name": name, "owner": {"login": owner}, "private": private,
            "description": f"{name} does a thing", "stargazers_count": stars, "language": "Python",
            "topics": ["tool"], "pushed_at": "2025-01-01T00:00:00Z", "created_at": "2020-01-01T00:00:00Z",
            "license": {"spdx_id": "MIT"}, "size": size, "default_branch": "main", "archived": archived,
            "fork": fork, "homepage": "", "forks_count": 1,
        }
        if readme is not None:
            self.readmes[full_name.lower()] = readme

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.calls.append(f"{request.method} {request.url.path}")
        if url.startswith("https://github.com/login/oauth/access_token"):
            form = dict(httpx.QueryParams(request.content.decode()))
            self.token_posts.append(form)
            token = self.codes.get(form.get("code"))
            if token and form.get("client_secret") == "csecret":
                return httpx.Response(200, json={"access_token": token, "token_type": "bearer", "scope": ""})
            return httpx.Response(200, json={"error": "bad_verification_code"})
        if self.rate_limited:
            return httpx.Response(403, headers={"X-RateLimit-Remaining": "0"}, json={"message": "rate limited"})
        path = request.url.path
        if path == "/user":
            token = request.headers.get("authorization", "").removeprefix("Bearer ")
            prof = self.profiles.get(token)
            return httpx.Response(200, json=prof) if prof else httpx.Response(401, json={})
        if path.startswith("/repos/"):
            parts = path.split("/")
            key = f"{parts[2]}/{parts[3]}".lower()
            if len(parts) == 4 and key in self.repos:
                return httpx.Response(200, json=self.repos[key])
            if len(parts) == 5 and parts[4] == "readme" and key in self.readmes:
                content = base64.b64encode(self.readmes[key].encode()).decode()
                return httpx.Response(200, json={"content": content, "encoding": "base64"})
            return httpx.Response(404, json={"message": "Not Found"})
        return httpx.Response(404, json={"message": "Not Found"})


class FakeShape:
    def __init__(self):
        self.repos = {"tiny/tool": public_repo("tiny/tool")}
        self.domains = [{"id": "parsing", "name": "Parsing", "blurb": "Reading text", "count": 3,
                         "keywords": ["parse"]}]

    def get_stats(self):
        return {"repos": 3, "eligible": 2}

    def list_domains(self):
        return self.domains

    def domain_repos(self, slug, limit=24, offset=0):
        items = list(self.repos.values())
        return items[offset:offset + limit], len(items)

    def get_repo(self, full_name):
        return self.repos.get(full_name.lower())

    def get_feed(self, day=None):
        if day is not None and day < date(2026, 1, 1):
            return None
        lead = self.repos["tiny/tool"]
        return {"date": "2026-12-05", "lead": lead, "picks": [], "byDomain": {}}


class FakeSearch:
    def __init__(self):
        self.calls = []

    def search_repos(self, query, *, language=None, domain=None, limit=10):
        self.calls.append((query, language, domain, limit))
        return [{"repo": public_repo("tiny/tool"), "score": 0.8, "why": "matches parse"}][:limit]

    def similar_repos(self, full_name, limit=6):
        return [public_repo("other/thing")]


def public_repo(full_name):
    owner, name = full_name.split("/")
    return {"id": full_name.replace("/", "-"), "full_name": full_name, "owner": owner, "name": name,
            "url": f"https://github.com/{full_name}", "status": "COMPLETE"}


def make_settings(tmp_path=None, **overrides):
    site = None
    if tmp_path is not None:
        site = tmp_path / "site"
        (site / "js").mkdir(parents=True, exist_ok=True)
        (site / "index.html").write_text("<!doctype html><title>Necromancer</title>home", encoding="utf-8")
        (site / "404.html").write_text("<!doctype html><title>Lost</title>not here", encoding="utf-8")
        (site / "js" / "config.js").write_text('window.NECRO_CONFIG = { api: "" };', encoding="utf-8")
        (site / ".secret").write_text("hidden", encoding="utf-8")
    values = dict(
        session_secret="test-secret-" + "x" * 32,
        github_oauth_client_id="cid",
        github_oauth_client_secret="csecret",
        github_tokens="ghp_server_token",
        github_api_base=API,
        public_base_url="http://testserver",
        dev_login=True,
        env="development",
        api_rate_limit_per_minute=100000,
        api_search_limit_per_minute=100000,
        api_cors_origins="https://friend.example",
        contrib_terms_version="2026-12-05",
        contrib_daily_limit=30,
        contrib_new_account_daily_limit=10,
        contrib_new_account_days=30,
        contrib_min_account_age_days=7,
        contrib_max_stars=5000,
        frontend_dir=site or "./does-not-exist",
    )
    values.update(overrides)
    return Settings(_env_file=None, **values)


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'api.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    yield factory
    engine.dispose()


@pytest.fixture
def github():
    return FakeGitHub()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def fakes():
    shape, search = FakeShape(), FakeSearch()
    services.override("shape", shape)
    services.override("search", search)
    yield shape, search
    services.reset()


@pytest.fixture
def build(db, github, clock, tmp_path):
    """build(**setting_overrides) -> app."""
    def _build(serve_site=True, rate_clock=None, **overrides):
        return create_app(make_settings(tmp_path, **overrides), session_factory=db, clock=clock,
                          github_transport=httpx.MockTransport(github.handler), serve_site=serve_site,
                          rate_clock=rate_clock)
    return _build


@pytest.fixture
def app(build):
    return build()


def client_for(app, base_url="http://testserver"):
    return TestClient(app, base_url=base_url, raise_server_exceptions=False)


def csrf(client) -> str:
    return client.get("/api/me").json()["csrf_token"]


def sign_in(app, login="digger", *, age_days=400, maintainer=False, terms=True):
    """A client signed in through dev login, with the house rules accepted."""
    c = client_for(app)
    token = csrf(c)
    r = c.post("/api/auth/dev-login", json={"login": login, "account_age_days": age_days, "maintainer": maintainer},
               headers={"X-CSRF-Token": token})
    assert r.status_code == 200, r.text
    c.headers["X-CSRF-Token"] = r.json()["csrf_token"]
    if terms:
        r = c.post("/api/me/terms", json={"version": "2026-12-05"})
        assert r.status_code == 200, r.text
    return c


def add_pool_repo(factory, full_name, *, gid, status="UNKNOWN", classified_by=None, stars=50, fork=False):
    with factory() as s:
        s.add(Repo(github_id=gid, full_name=full_name, stars=stars, status=status, classified_by=classified_by,
                   is_fork=fork, size_kb=10, readme="# readme", description="pool repo",
                   topics=json.dumps(["x"])))
        s.commit()
