"""The public read API, the site, and the protective layers around them."""
from test_api_fixtures import *  # noqa: F401,F403
from test_api_fixtures import add_pool_repo, client_for

from necromancer.api import services


def test_health_counts_without_services(app, db):
    add_pool_repo(db, "a/one", gid=1, status="COMPLETE")
    add_pool_repo(db, "a/two", gid=2, status="DEAD")
    services.reset()
    r = client_for(app).get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["repos"] == 2 and body["eligible"] == 1
    assert set(body) == {"ok", "version", "generated", "repos", "eligible"}
    assert r.headers["cache-control"] == "no-store"


def test_read_endpoints_use_the_services(app, fakes):
    c = client_for(app)
    assert c.get("/api/stats").json() == {"repos": 3, "eligible": 2}
    assert c.get("/api/domains").json()["domains"][0]["id"] == "parsing"
    d = c.get("/api/domains/parsing?limit=5").json()
    assert d["domain"]["name"] == "Parsing" and d["total"] == 1
    assert c.get("/api/feed").json()["lead"]["full_name"] == "tiny/tool"
    r = c.get("/api/repos/tiny/tool").json()
    assert r["repo"]["full_name"] == "tiny/tool" and r["similar"][0]["full_name"] == "other/thing"
    s = c.get("/api/search", params={"q": "  parse   csv ", "language": "Python", "limit": 3}).json()
    assert s["query"] == "parse csv" and s["count"] == 1 and "took_ms" in s
    assert fakes[1].calls[-1] == ("parse csv", "Python", None, 3)


def test_read_refusals(app, fakes):
    c = client_for(app)
    assert c.get("/api/domains/nope").status_code == 404
    assert c.get("/api/domains/Bad_Slug").json()["error"]["code"] == "bad_slug"
    assert c.get("/api/feed?date=2020-01-01").status_code == 404
    assert c.get("/api/feed?date=05-12-2026").json()["error"]["code"] == "bad_date"
    assert c.get("/api/repos/nobody/here").status_code == 404
    assert c.get("/api/repos/-bad/x").status_code == 400
    assert c.get("/api/search").status_code == 422
    assert c.get("/api/search", params={"q": "x" * 201}).status_code == 422
    assert c.get("/api/search", params={"q": "x", "limit": 51}).status_code == 422
    assert c.get("/api/search", params={"q": "x", "limit": 0}).status_code == 422
    assert c.get("/api/search", params={"q": "   "}).status_code == 400
    assert c.get("/api/search", params={"q": "x", "language": "<script>"}).status_code == 400
    body = c.get("/api/does/not/exist").json()
    assert body["error"]["code"] == "not_found"


def test_missing_service_is_a_clear_503(app):
    services.reset()
    services.override("shape", object())  # a module without the functions
    try:
        r = client_for(app).get("/api/stats")
        assert r.status_code == 503
        assert r.json()["error"]["code"] == "service_unavailable"
    finally:
        services.reset()


def test_missing_search_keeps_the_repo_page(app, fakes):
    services.override("search", object())
    r = client_for(app).get("/api/repos/tiny/tool")
    assert r.status_code == 200 and r.json()["similar"] == []
    assert client_for(app).get("/api/search?q=x").status_code == 503


def test_crash_gives_no_stack_trace(app, fakes):
    def boom():
        raise RuntimeError("secret internals /path/to/file.py")
    fakes[0].get_stats = boom
    r = client_for(app).get("/api/stats")
    assert r.status_code == 500
    assert r.json() == {"error": {"code": "internal", "message": "Something went wrong on our side."}}
    assert "secret" not in r.text and "Traceback" not in r.text


def test_etag_and_cache_headers(app, fakes):
    c = client_for(app)
    r = c.get("/api/domains")
    assert "public" in r.headers["cache-control"] and r.headers["etag"].startswith('W/"')
    again = c.get("/api/domains", headers={"If-None-Match": r.headers["etag"]})
    assert again.status_code == 304 and again.content == b""


def test_security_headers(app, fakes):
    c = client_for(app)
    r = c.get("/api/stats")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["content-security-policy"].startswith("default-src 'none'")
    assert "strict-transport-security" not in r.headers  # http base url


def test_hsts_when_https(build, fakes):
    app = build(public_base_url="https://necro.example")
    r = client_for(app, "https://testserver").get("/api/stats")
    assert "max-age" in r.headers["strict-transport-security"]


def test_cors_only_for_listed_origins(app, fakes):
    c = client_for(app)
    ok = c.get("/api/stats", headers={"Origin": "https://friend.example"})
    assert ok.headers["access-control-allow-origin"] == "https://friend.example"
    assert ok.headers["access-control-allow-credentials"] == "true"
    bad = c.get("/api/stats", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in bad.headers
    pre = c.options("/api/contributions", headers={"Origin": "https://friend.example",
                                                   "Access-Control-Request-Method": "POST",
                                                   "Access-Control-Request-Headers": "X-CSRF-Token"})
    assert pre.status_code == 200


def test_rate_limit_with_retry_after(build, fakes):
    seconds = {"v": 0.0}
    app = build(api_rate_limit_per_minute=3, api_search_limit_per_minute=2, rate_clock=lambda: seconds["v"])
    c = client_for(app)
    assert [c.get("/api/stats").status_code for _ in range(3)] == [200, 200, 200]
    r = c.get("/api/stats")
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
    assert r.json()["error"]["code"] == "rate_limited"
    assert c.get("/api/health").status_code == 200  # never limited
    seconds["v"] += 60
    assert c.get("/api/search?q=a").status_code == 200
    assert c.get("/api/search?q=b").status_code == 200
    assert c.get("/api/search?q=c").status_code == 429  # the tighter search bucket


def test_rate_limit_ignores_forged_forwarded_for(build, fakes, monkeypatch):
    monkeypatch.delenv("TRUST_PROXY", raising=False)
    app = build(api_rate_limit_per_minute=2, rate_clock=lambda: 0.0)
    c = client_for(app)
    for i in range(2):
        c.get("/api/stats", headers={"X-Forwarded-For": f"10.0.0.{i}"})
    assert c.get("/api/stats", headers={"X-Forwarded-For": "10.0.0.99"}).status_code == 429


def test_trust_proxy_uses_forwarded_for(build, fakes, monkeypatch):
    monkeypatch.setenv("TRUST_PROXY", "1")
    app = build(api_rate_limit_per_minute=1, rate_clock=lambda: 0.0)
    c = client_for(app)
    assert c.get("/api/stats", headers={"X-Forwarded-For": "1.1.1.1"}).status_code == 200
    assert c.get("/api/stats", headers={"X-Forwarded-For": "2.2.2.2"}).status_code == 200
    assert c.get("/api/stats", headers={"X-Forwarded-For": "1.1.1.1"}).status_code == 429


def test_body_size_limit(app):
    c = client_for(app)
    token = c.get("/api/me").json()["csrf_token"]
    r = c.post("/api/contributions", content=b"x" * (70 * 1024),
               headers={"Content-Type": "application/json", "X-CSRF-Token": token})
    assert r.status_code == 413


def test_site_is_served_with_generated_config(app):
    c = client_for(app)
    assert "home" in c.get("/").text
    cfg = c.get("/js/config.js")
    assert '"/api"' in cfg.text and cfg.headers["content-type"].startswith("text/javascript")
    lost = c.get("/no/such/page")
    assert lost.status_code == 404 and "not here" in lost.text
    assert c.get("/.secret").status_code == 404
    assert "fonts.googleapis.com" in c.get("/").headers["content-security-policy"]


def test_no_site_flag(build):
    c = client_for(build(serve_site=False))
    assert c.get("/").status_code == 404
    assert c.get("/js/config.js").status_code == 404


def test_api_index_and_docs(app):
    c = client_for(app)
    idx = c.get("/api").json()
    paths = {(e["method"], e["path"]) for e in idx["endpoints"]}
    assert ("GET", "/api/search") in paths and ("POST", "/api/contributions") in paths
    assert idx["find_existing"]["path"] == "/api/search"
    assert c.get("/api/openapi.json").status_code == 200
    assert c.get("/api/docs").status_code == 200


def test_access_log_has_no_query_or_address(app, fakes):
    from loguru import logger

    lines = []
    sink = logger.add(lambda m: lines.append(str(m)), level="INFO")
    try:
        client_for(app).get("/api/search?q=my+secret+query", headers={"Cookie": "necro_session=abc"})
    finally:
        logger.remove(sink)
    joined = "\n".join(lines)
    assert "/api/search" in joined
    assert "secret" not in joined and "testclient" not in joined and "necro_session" not in joined
