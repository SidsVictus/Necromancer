"""The parked contribution page, served from the API server only when asked."""
from test_api_fixtures import *  # noqa: F401,F403
from test_api_fixtures import client_for

from fastapi import FastAPI
from fastapi.testclient import TestClient

from necromancer.api import site
from necromancer.api.app import quiet_telemetry


def test_parked_pages_are_off_by_default(build, monkeypatch):
    monkeypatch.delenv("NECRO_PARKED", raising=False)
    c = client_for(build())
    assert c.get("/FRONTEND-PARKED/contribute/").status_code == 404
    assert c.get("/FRONTEND/index.html").status_code == 404
    assert "home" in c.get("/").text  # the site itself is unchanged


def test_parked_flag_must_be_a_yes(build, monkeypatch):
    monkeypatch.setenv("NECRO_PARKED", "0")
    assert client_for(build()).get("/FRONTEND-PARKED/contribute/").status_code == 404


def test_parked_pages_on(build, monkeypatch):
    monkeypatch.setenv("NECRO_PARKED", "1")
    c = client_for(build())
    page = c.get("/FRONTEND-PARKED/contribute/")
    assert page.status_code == 200 and "The Dig" in page.text
    assert page.headers["cache-control"] == "no-cache"
    # Its ../../FRONTEND/... links resolve to the site folder.
    assert "home" in c.get("/FRONTEND/index.html").text
    assert c.get("/FRONTEND/js/config.js").status_code == 200
    # The rest keeps working.
    assert "home" in c.get("/").text
    assert '"/api"' in c.get("/js/config.js").text
    assert c.get("/api/me").status_code == 200
    assert c.get("/FRONTEND/.secret").status_code == 404


def test_parked_pages_need_the_site(build, monkeypatch):
    monkeypatch.setenv("NECRO_PARKED", "1")
    c = client_for(build(serve_site=False))
    assert c.get("/FRONTEND-PARKED/contribute/").status_code == 404


def test_mount_parked_skips_a_missing_folder(tmp_path):
    app = FastAPI(**quiet_telemetry())
    assert site.mount_parked(app, tmp_path, tmp_path / "nope") is False


def test_mount_parked_hides_dotfiles(tmp_path):
    parked = tmp_path / "parked"
    (parked / "page").mkdir(parents=True)
    (parked / "page" / "index.html").write_text("parked page", encoding="utf-8")
    (parked / ".env").write_text("secret", encoding="utf-8")
    sitedir = tmp_path / "site"
    sitedir.mkdir()
    (sitedir / "index.html").write_text("home", encoding="utf-8")
    app = FastAPI(**quiet_telemetry())
    assert site.mount_parked(app, sitedir, parked) is True
    c = TestClient(app)
    assert c.get("/FRONTEND-PARKED/page/").text == "parked page"
    assert c.get("/FRONTEND-PARKED/.env").status_code == 404
    assert c.get("/FRONTEND/index.html").text == "home"
