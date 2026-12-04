"""GitHub sign-in against a fake GitHub, sessions, cookies and CSRF."""
from urllib.parse import parse_qs, urlsplit

from test_api_fixtures import *  # noqa: F401,F403
from test_api_fixtures import client_for, csrf, sign_in

from sqlalchemy import select

from necromancer.api.auth import safe_next
from necromancer.db.models import User


def _start(c, next_url="/contribute/"):
    r = c.get("/api/auth/login", params={"next": next_url}, follow_redirects=False)
    assert r.status_code == 302
    loc = urlsplit(r.headers["location"])
    q = parse_qs(loc.query)
    return r, loc, q


def test_login_redirects_to_github_with_no_scope(app):
    c = client_for(app)
    r, loc, q = _start(c)
    assert loc.netloc == "github.com" and loc.path == "/login/oauth/authorize"
    assert q["client_id"] == ["cid"]
    assert q["redirect_uri"] == ["http://testserver/api/auth/callback"]
    assert "scope" not in q
    cookie = r.headers["set-cookie"]
    assert "necro_oauth=" in cookie and "HttpOnly" in cookie and "samesite=lax" in cookie.lower()
    assert "Path=/api/auth" in cookie


def test_full_flow_stores_only_public_profile(app, db, github):
    c = client_for(app)
    _, _, q = _start(c, "/contribute/?x=1")
    r = c.get("/api/auth/callback", params={"code": "good", "state": q["state"][0]}, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/contribute/?x=1"
    cookies = r.headers.get_list("set-cookie")
    session = next(h for h in cookies if h.startswith("necro_session="))
    assert "HttpOnly" in session and "samesite=lax" in session.lower() and "Secure" not in session
    assert "Max-Age=2592000" in session
    me = c.get("/api/me").json()
    assert me["signed_in"] and me["user"]["login"] == "alice"
    with db() as s:
        u = s.scalar(select(User))
        assert (u.github_id, u.login, u.avatar_url) == (101, "alice", "https://avatars.example/a")
        assert u.github_created_at.year == 2015
        stored = " ".join(str(getattr(u, col.name)) for col in User.__table__.columns)
    assert "gho_secret_token" not in stored and "alice@example.com" not in stored
    assert "gho_secret_token" not in r.text and all("gho_" not in h for h in cookies)
    assert github.token_posts[0]["redirect_uri"] == "http://testserver/api/auth/callback"


def test_secure_cookie_on_https(build):
    app = build(public_base_url="https://necro.example")
    c = client_for(app, "https://testserver")
    r = c.get("/api/auth/login", follow_redirects=False)
    assert "Secure" in r.headers["set-cookie"]
    q = parse_qs(urlsplit(r.headers["location"]).query)
    r = c.get("/api/auth/callback", params={"code": "good", "state": q["state"][0]}, follow_redirects=False)
    assert all("Secure" in h for h in r.headers.get_list("set-cookie"))


def test_bad_state_is_refused(app):
    c = client_for(app)
    _, _, q = _start(c)
    r = c.get("/api/auth/callback", params={"code": "good", "state": q["state"][0] + "x"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "bad_state"
    assert c.get("/api/auth/callback", params={"code": "good"}).status_code == 400


def test_state_without_its_cookie_is_refused(app):
    c1, c2 = client_for(app), client_for(app)
    _, _, q = _start(c1)
    # Someone else's browser (no matching cookie) cannot use the link.
    r = c2.get("/api/auth/callback", params={"code": "good", "state": q["state"][0]})
    assert r.status_code == 400


def test_replayed_state_is_refused(app):
    c = client_for(app)
    _, _, q = _start(c)
    nonce = c.cookies.get("necro_oauth")
    ok = c.get("/api/auth/callback", params={"code": "good", "state": q["state"][0]}, follow_redirects=False)
    assert ok.status_code == 302
    c.cookies.set("necro_oauth", nonce, path="/api/auth")
    again = c.get("/api/auth/callback", params={"code": "good", "state": q["state"][0]}, follow_redirects=False)
    assert again.status_code == 400


def test_expired_state_is_refused(app, clock):
    c = client_for(app)
    _, _, q = _start(c)
    clock.advance(minutes=11)
    r = c.get("/api/auth/callback", params={"code": "good", "state": q["state"][0]})
    assert r.status_code == 400


def test_bad_code_from_github(app):
    c = client_for(app)
    _, _, q = _start(c)
    r = c.get("/api/auth/callback", params={"code": "forged", "state": q["state"][0]})
    assert r.status_code == 502 and r.json()["error"]["code"] == "github_failed"


def test_user_said_no_on_github(app):
    c = client_for(app)
    _, _, q = _start(c, "/contribute/")
    r = c.get("/api/auth/callback", params={"error": "access_denied", "state": q["state"][0]}, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/contribute/"
    assert c.get("/api/me").json()["signed_in"] is False


def test_open_redirects_are_blocked(app):
    for evil in ("https://evil.example/", "//evil.example", "/\\evil.example", "\\\\evil.example",
                 "javascript:alert(1)", "http:evil.example", "/ok\r\nSet-Cookie: x", "https://testserver.evil.example/"):
        c = client_for(app)
        _, _, q = _start(c, evil)
        r = c.get("/api/auth/callback", params={"code": "good", "state": q["state"][0]}, follow_redirects=False)
        assert r.headers["location"] == "/", evil


def test_safe_next_allows_own_and_listed_origins(app):
    ctx = app.state.ctx
    assert safe_next("/contribute/#dig", ctx) == "/contribute/#dig"
    assert safe_next("http://testserver/contribute/", ctx) == "http://testserver/contribute/"
    assert safe_next("https://friend.example/x", ctx) == "https://friend.example/x"
    assert safe_next("contribute", ctx) == "/"


def test_banned_user_cannot_sign_in(app, db):
    with db() as s:
        s.add(User(github_id=101, login="alice", is_banned=True))
        s.commit()
    c = client_for(app)
    _, _, q = _start(c)
    r = c.get("/api/auth/callback", params={"code": "good", "state": q["state"][0]}, follow_redirects=False)
    assert r.status_code == 403
    assert "necro_session" not in r.headers.get("set-cookie", "")


def test_maintainers_from_env(build, db, monkeypatch):
    monkeypatch.setenv("NECRO_MAINTAINERS", "Alice, someone")
    app = build()
    c = client_for(app)
    _, _, q = _start(c)
    c.get("/api/auth/callback", params={"code": "good", "state": q["state"][0]}, follow_redirects=False)
    assert c.get("/api/me").json()["user"]["is_maintainer"] is True


def test_logout_clears_the_session(app):
    c = sign_in(app)
    assert c.get("/api/me").json()["signed_in"]
    r = c.post("/api/auth/logout")
    assert r.status_code == 200
    assert c.get("/api/me").json()["signed_in"] is False


def test_tampered_session_cookie_is_ignored(app):
    c = sign_in(app)
    good = c.cookies.get("necro_session")
    # Replace the cookie rather than add a second one beside it (some HTTP
    # client versions keep both and send the untouched one first), and change
    # enough of the signature that it cannot match by accident.
    bad = good[:-8] + ("A" * 8 if not good.endswith("A" * 8) else "B" * 8)
    c.cookies.clear()
    c.cookies.set("necro_session", bad)
    assert c.get("/api/me").json()["signed_in"] is False


def test_session_expires(app, clock):
    c = sign_in(app)
    clock.advance(days=31)
    assert c.get("/api/me").json()["signed_in"] is False


def test_csrf_required_on_state_changes(app):
    c = sign_in(app)
    good = c.headers.pop("X-CSRF-Token")
    assert c.post("/api/me/terms", json={"version": "2026-12-05"}).json()["error"]["code"] == "csrf"
    assert c.post("/api/me/terms", json={"version": "2026-12-05"},
                  headers={"X-CSRF-Token": "wrong" * 5}).status_code == 403
    assert c.delete("/api/me").status_code == 403
    # The readable cookie alone is not enough: it must come back as a header.
    assert c.post("/api/auth/logout").status_code == 403
    ok = c.post("/api/me/terms", json={"version": "2026-12-05"}, headers={"X-CSRF-Token": good})
    assert ok.status_code == 200


def test_cross_site_origin_refused(app):
    c = sign_in(app)
    r = c.post("/api/me/terms", json={"version": "2026-12-05"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "bad_origin"
    ok = c.post("/api/me/terms", json={"version": "2026-12-05"}, headers={"Origin": "https://friend.example"})
    assert ok.status_code == 200


def test_every_state_changing_route_has_csrf():
    from necromancer.api.auth import csrf_protect
    from necromancer.api.routes import admin, auth as auth_routes, contrib

    routers = [admin.router, auth_routes.router, auth_routes.dev_router(), contrib.router]
    checked = 0
    for router in routers:
        for route in router.routes:
            if route.methods & {"POST", "PUT", "PATCH", "DELETE"}:
                deps = [d.call for d in route.dependant.dependencies]
                router_deps = [d.dependency for d in router.dependencies]
                assert csrf_protect in deps + router_deps, route.path
                checked += 1
    assert checked >= 9


def test_dev_login_needs_csrf_cookie(app):
    c = client_for(app)
    assert c.post("/api/auth/dev-login", json={}).status_code == 403
    token = csrf(c)
    assert c.post("/api/auth/dev-login", json={}, headers={"X-CSRF-Token": token}).status_code == 200


def test_dev_login_only_in_development(build):
    c = client_for(build(env="production"))
    token = csrf(c)
    assert c.post("/api/auth/dev-login", json={}, headers={"X-CSRF-Token": token}).status_code == 404
    c = client_for(build(dev_login=False))
    token = csrf(c)
    assert c.post("/api/auth/dev-login", json={}, headers={"X-CSRF-Token": token}).status_code == 404


def test_contributions_switched_off(build, fakes):
    app = build(session_secret="", dev_login=False)
    c = client_for(app)
    me = c.get("/api/me").json()
    assert me == {"contributions_enabled": False, "signed_in": False, "message": "contributions are switched off"}
    for path in ("/api/lookup?repo=a/b", "/api/contributions/mine", "/api/review/next", "/api/medals",
                 "/api/admin/disputes", "/api/auth/login"):
        r = c.get(path)
        assert r.status_code == 503 and r.json()["error"]["message"] == "contributions are switched off", path
    assert c.get("/api/stats").status_code == 200  # the read API still works


def test_oauth_off_but_dev_login_on(build):
    app = build(github_oauth_client_id="", github_oauth_client_secret="")
    c = client_for(app)
    assert c.get("/api/me").json()["sign_in"]["github"] is False
    assert c.get("/api/auth/login").json()["error"]["code"] == "oauth_off"
