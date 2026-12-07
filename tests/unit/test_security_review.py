"""Regression tests from the security review of the contribution backend.

One section per finding: forged proxy headers, GitHub lookups before the
daily allowance, the allowance under concurrent requests, maintainers taken
off the list, oversized ids, the lookup cache, and dev login without an
explicit development environment.
"""
import threading
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
from test_api_fixtures import *  # noqa: F401,F403
from test_api_fixtures import T0, add_pool_repo, client_for, csrf, make_settings, sign_in

from sqlalchemy import func, select

from necromancer.api import github as api_github
from necromancer.api.app import create_app
from necromancer.api.net import client_ip
from necromancer.config import Settings
from necromancer.contrib import service
from necromancer.contrib.rules import RuleError
from necromancer.db.models import Contribution, Repo, Review, User

XFF = b"x-forwarded-for"


def raise_many(c, repos, label="COMPLETE"):
    r = c.post("/api/contributions", json={"items": [{"repo": repo, "label": label} for repo in repos]})
    assert r.status_code == 200, r.text
    return r.json()


def oauth_sign_in(app, code="good"):
    c = client_for(app)
    r = c.get("/api/auth/login", follow_redirects=False)
    state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
    r = c.get("/api/auth/callback", params={"code": code, "state": state}, follow_redirects=False)
    assert r.status_code == 302, r.text
    c.headers["X-CSRF-Token"] = csrf(c)
    return c


# ---------------------------------------------------------------------------
# 1. X-Forwarded-For sent as several header lines
# ---------------------------------------------------------------------------

def test_forged_first_forwarded_line_cannot_pick_the_address():
    # A proxy that adds its own header line leaves the visitor's forged line first.
    scope = {"client": ("10.0.0.1", 1), "headers": [(XFF, b"9.9.9.9"), (XFF, b"203.0.113.7")]}
    assert client_ip(scope, 1) == "203.0.113.7"


def test_hops_are_counted_from_the_right_across_all_lines():
    scope = {"client": ("10.0.0.1", 1),
             "headers": [(XFF, b"9.9.9.9, 8.8.8.8"), (b"accept", b"*/*"), (XFF, b"203.0.113.7"), (XFF, b"10.1.1.1")]}
    assert client_ip(scope, 1) == "10.1.1.1"
    assert client_ip(scope, 2) == "203.0.113.7"
    assert client_ip(scope, 4) == "9.9.9.9"
    assert client_ip(scope, 5) == "10.0.0.1"   # fewer entries than hops: the socket address
    assert client_ip(scope, 0) == "10.0.0.1"   # no trusted proxy: the header is ignored
    one_line = {"client": ("10.0.0.1", 1), "headers": [(XFF, b"9.9.9.9, 203.0.113.7")]}
    assert client_ip(one_line, 1) == "203.0.113.7"


def test_forged_forwarded_line_does_not_dodge_the_rate_limit(build, fakes, monkeypatch):
    monkeypatch.setenv("TRUST_PROXY", "1")
    app = build(api_rate_limit_per_minute=1, rate_clock=lambda: 0.0)
    c = client_for(app)
    assert c.get("/api/stats", headers=[("X-Forwarded-For", "1.1.1.1"), ("X-Forwarded-For", "5.5.5.5")]).status_code == 200
    assert c.get("/api/stats", headers=[("X-Forwarded-For", "2.2.2.2"), ("X-Forwarded-For", "5.5.5.5")]).status_code == 429


# ---------------------------------------------------------------------------
# 2. No GitHub lookups past the daily allowance
# ---------------------------------------------------------------------------

def repo_lookups(github):
    return [c for c in github.calls if c.startswith("GET /repos/")]


def test_spent_allowance_means_no_github_lookups(build, github):
    app = build(contrib_daily_limit=1)
    for name in ("one", "two", "three"):
        github.add_repo(f"tiny/{name}", gid=len(github.repos) + 1)
    alice = sign_in(app, "alice")
    assert len(raise_many(alice, ["tiny/one"])["accepted"]) == 1
    github.calls.clear()

    out = raise_many(alice, ["tiny/two", "tiny/three"])
    assert repo_lookups(github) == []
    assert out["accepted"] == [] and [r["code"] for r in out["refused"]] == ["daily_limit"] * 2


def test_lookups_are_capped_to_what_the_allowance_permits(build, github):
    app = build(contrib_daily_limit=2)
    for name in ("a", "b", "c", "d"):
        github.add_repo(f"tiny/{name}", gid=len(github.repos) + 1)
    alice = sign_in(app, "alice")
    github.calls.clear()

    out = raise_many(alice, ["tiny/a", "tiny/b", "tiny/c", "tiny/d"])
    asked = repo_lookups(github)
    assert any("/repos/tiny/a" in c for c in asked) and any("/repos/tiny/b" in c for c in asked)
    assert not any("/repos/tiny/c" in c or "/repos/tiny/d" in c for c in asked)
    assert [a["repo"] for a in out["accepted"]] == ["tiny/a", "tiny/b"]
    assert [(r["repo"], r["code"]) for r in out["refused"]] == [("tiny/c", "daily_limit"), ("tiny/d", "daily_limit")]


def test_projects_already_in_the_pool_need_no_lookup_and_still_work(build, github, db):
    app = build(contrib_daily_limit=2)
    add_pool_repo(db, "tiny/known", gid=7)
    github.add_repo("tiny/new", gid=8)
    alice = sign_in(app, "alice")
    out = raise_many(alice, ["tiny/known", "tiny/new"])
    assert [a["repo"] for a in out["accepted"]] == ["tiny/known", "tiny/new"] and out["refused"] == []


# ---------------------------------------------------------------------------
# 3. The daily allowance when two requests arrive at the same moment
# ---------------------------------------------------------------------------

ONE_A_DAY = service.ContribConfig(daily_limit=1, new_account_daily_limit=1)


def make_person(db, login, gid):
    with db() as s:
        u = User(github_id=gid, login=login, created_at=T0 - timedelta(days=30),
                 github_created_at=T0 - timedelta(days=900), terms_version=ONE_A_DAY.terms_version)
        s.add(u)
        s.commit()
        return u.id


def race(db, monkeypatch, jobs):
    """Run the jobs in threads, holding each one just after it has counted
    today's use, which is the moment two requests used to slip past together."""
    real = service._count_today
    barrier = threading.Barrier(len(jobs))

    def counted(session, model, user_id, now):
        n = real(session, model, user_id, now)
        try:
            barrier.wait(timeout=1.5)
        except threading.BrokenBarrierError:
            pass
        return n

    monkeypatch.setattr(service, "_count_today", counted)
    refused, crashed = [], []

    def run(job):
        s = db()
        try:
            job(s)
            s.commit()
        except RuleError as exc:
            s.rollback()
            refused.append(exc.code)
        except Exception as exc:  # noqa: BLE001 - reported by the assertion below
            s.rollback()
            crashed.append(repr(exc))
        finally:
            s.close()

    threads = [threading.Thread(target=run, args=(job,)) for job in jobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert crashed == []
    return refused


def test_two_batches_at_once_cannot_beat_the_daily_limit(db, monkeypatch):
    add_pool_repo(db, "tiny/one", gid=1)
    add_pool_repo(db, "tiny/two", gid=2)
    uid = make_person(db, "alice", 501)

    def batch(repo):
        def job(s):
            return service.submit_batch(s, s.get(User, uid), [{"repo": repo, "label": "COMPLETE"}], {},
                                        ONE_A_DAY, T0)
        return job

    race(db, monkeypatch, [batch("tiny/one"), batch("tiny/two")])
    with db() as s:
        assert s.scalar(select(func.count()).select_from(Contribution).where(Contribution.user_id == uid)) == 1


def test_two_looks_at_once_cannot_beat_the_daily_limit(db, monkeypatch):
    add_pool_repo(db, "tiny/one", gid=1)
    add_pool_repo(db, "tiny/two", gid=2)
    bob, carol, alice = make_person(db, "bob", 502), make_person(db, "carol", 503), make_person(db, "alice", 501)
    with db() as s:
        ids = []
        for who, repo, gid in ((bob, "tiny/one", 1), (carol, "tiny/two", 2)):
            c = Contribution(user_id=who, full_name=repo, github_id=gid, label="COMPLETE", state="pending",
                             looks_needed=1, created_at=T0 - timedelta(days=1))
            s.add(c)
            s.flush()
            ids.append(c.id)
        s.commit()

    def look(cid):
        def job(s):
            return service.record_review(s, s.get(User, alice), cid, "COMPLETE", None, ONE_A_DAY, T0)
        return job

    refused = race(db, monkeypatch, [look(ids[0]), look(ids[1])])
    with db() as s:
        assert s.scalar(select(func.count()).select_from(Review).where(Review.user_id == alice)) == 1
    assert refused == ["daily_limit"]


# ---------------------------------------------------------------------------
# 4. A login taken off NECRO_MAINTAINERS
# ---------------------------------------------------------------------------

def test_login_removed_from_the_list_loses_maintainer_rights(build, db, monkeypatch):
    monkeypatch.setenv("NECRO_MAINTAINERS", "alice")
    before = build(dev_login=False)
    alice = oauth_sign_in(before)
    assert alice.get("/api/me").json()["user"]["is_maintainer"] is True
    assert alice.get("/api/admin/disputes").status_code == 200

    # The server comes back with the name taken off the list; her session is still good.
    monkeypatch.setenv("NECRO_MAINTAINERS", "someone-else")
    after = build(dev_login=False)
    same = client_for(after)
    same.cookies.set("necro_session", alice.cookies.get("necro_session"))
    r = same.get("/api/admin/disputes")
    assert r.status_code == 403 and r.json()["error"]["code"] == "not_maintainer"
    assert same.get("/api/me").json()["user"]["is_maintainer"] is False
    with db() as s:
        assert s.scalar(select(User.is_maintainer).where(User.login == "alice")) is False
    # Signing in again does not bring it back either.
    assert oauth_sign_in(after).get("/api/admin/disputes").status_code == 403


def test_listed_maintainer_and_dev_maintainer_keep_working(build, monkeypatch):
    monkeypatch.setenv("NECRO_MAINTAINERS", "Alice")
    listed = oauth_sign_in(build(dev_login=False))
    assert listed.get("/api/admin/disputes").status_code == 200
    assert listed.get("/api/admin/disputes").status_code == 200  # and stays so on the next request
    monkeypatch.delenv("NECRO_MAINTAINERS")
    boss = sign_in(build(), "boss", maintainer=True)  # set by hand through dev login, on no list
    assert boss.get("/api/admin/disputes").status_code == 200
    assert boss.get("/api/me").json()["user"]["is_maintainer"] is True


# ---------------------------------------------------------------------------
# 5. Ids too large for the database
# ---------------------------------------------------------------------------

def test_oversized_skip_id_is_not_a_crash(app, github):
    github.add_repo("tiny/tool", gid=1)
    raise_many(sign_in(app, "alice"), ["tiny/tool"])
    bob = sign_in(app, "bob")
    for skip in ("9" * 40, "-" + "9" * 40, "7," + "9" * 30 + ",0,-3"):
        r = bob.get("/api/review/next", params={"skip": skip})
        assert r.status_code == 200, (skip, r.text)
        assert r.json()["item"] is not None
    # A real id beside the impossible ones is still passed over.
    assert bob.get("/api/review/next", params={"skip": "9" * 30 + ",1"}).json()["item"] is None
    assert bob.get("/api/review/next", params={"skip": "abc"}).status_code == 400


def test_oversized_id_in_a_maintainer_route_is_not_a_crash(app):
    boss = sign_in(app, "boss", maintainer=True)
    huge = "9" * 40
    for path in (f"/api/admin/disputes/{huge}", f"/api/admin/conflicts/{huge}"):
        r = boss.post(path, json={"label": "DEAD"})
        assert r.status_code in (404, 409, 422), (path, r.status_code)


# ---------------------------------------------------------------------------
# 6. The lookup cache
# ---------------------------------------------------------------------------

def test_lookup_cache_drops_what_has_expired(app, github, clock):
    for name in ("a", "b"):
        github.add_repo(f"tiny/{name}", gid=len(github.repos) + 1)
    c = sign_in(app)
    cache = app.state.ctx.lookup_cache
    assert c.get("/api/lookup", params={"repo": "tiny/a"}).status_code == 200
    assert c.get("/api/lookup", params={"repo": "tiny/nothing"}).status_code == 404
    assert {"tiny/a", "tiny/nothing"} <= set(cache)
    clock.advance(seconds=api_github.LOOKUP_TTL + 1)
    assert c.get("/api/lookup", params={"repo": "tiny/b"}).status_code == 200
    assert set(cache) == {"tiny/b"}


def test_lookup_cache_never_grows_past_its_cap(app, monkeypatch):
    ctx = app.state.ctx
    monkeypatch.setattr(api_github, "LOOKUP_CACHE_MAX", 5)
    for i in range(12):
        api_github._remember(ctx, f"o/r{i}", "missing", 1000.0 + i)
    assert len(ctx.lookup_cache) == 5 and "o/r11" in ctx.lookup_cache and "o/r0" not in ctx.lookup_cache


def test_only_the_start_of_a_huge_readme_is_kept(app, github, db):
    github.add_repo("tiny/big", gid=1, readme="# Big\n" + "x" * 600_000)
    c = sign_in(app)
    body = c.get("/api/lookup", params={"repo": "tiny/big"}).json()
    assert body["repo"]["readme_start"].startswith("# Big")
    kept = app.state.ctx.lookup_cache["tiny/big"][1]["_readme"]
    assert len(kept) == api_github.LOOKUP_README_MAX < 100_000
    assert len(raise_many(c, ["tiny/big"])["accepted"]) == 1
    with db() as s:
        assert len(s.scalar(select(Repo.readme).where(Repo.full_name == "tiny/big"))) == api_github.LOOKUP_README_MAX


# ---------------------------------------------------------------------------
# 7. Dev login only when the environment is explicitly development
# ---------------------------------------------------------------------------

def app_from(settings, db, github, clock):
    return create_app(settings, session_factory=db, clock=clock,
                      github_transport=httpx.MockTransport(github.handler), serve_site=False)


def settings_without_env(tmp_path, **extra):
    given = make_settings(tmp_path).model_dump()
    given.pop("env")
    given.update(extra)
    return Settings(_env_file=None, **given)


def test_dev_login_is_off_when_the_environment_is_not_stated(db, github, clock, tmp_path, monkeypatch):
    monkeypatch.delenv("ENV", raising=False)
    settings = settings_without_env(tmp_path)
    assert settings.dev_login is True and settings.env == "development"  # only the default says so
    app = app_from(settings, db, github, clock)
    assert app.state.ctx.dev_login_enabled is False
    c = client_for(app)
    me = c.get("/api/me").json()
    assert me["sign_in"]["dev"] is False
    r = c.post("/api/auth/dev-login", json={"maintainer": True}, headers={"X-CSRF-Token": me["csrf_token"]})
    assert r.status_code == 404 and "necro_session" not in r.headers.get("set-cookie", "")


def test_dev_login_without_a_stated_environment_does_not_switch_contributions_on(db, github, clock, tmp_path,
                                                                                 monkeypatch):
    monkeypatch.delenv("ENV", raising=False)
    settings = settings_without_env(tmp_path, github_oauth_client_id="", github_oauth_client_secret="")
    app = app_from(settings, db, github, clock)
    assert app.state.ctx.contributions_enabled is False
    assert client_for(app).get("/api/me").json()["contributions_enabled"] is False


def test_dev_login_works_when_the_environment_says_development(db, github, clock, tmp_path, monkeypatch):
    monkeypatch.setenv("ENV", "development")   # from the environment, not a default
    app = app_from(settings_without_env(tmp_path), db, github, clock)
    assert app.state.ctx.dev_login_enabled is True
    assert sign_in(app, "digger").get("/api/me").json()["signed_in"] is True
    monkeypatch.setenv("ENV", "production")
    assert app_from(settings_without_env(tmp_path), db, github, clock).state.ctx.dev_login_enabled is False
