"""Open a generated labelling form in headless Chromium (slow: needs Playwright's browser)."""
import json
from datetime import UTC, datetime

import pytest

from necromancer.scripts import draw_benchmark_set as d

pytestmark = pytest.mark.slow
KEY = "necro_eval_labels_v1"


def _form(tmp_path):
    rows = [{"full_name": f"testdata-fake/repo-{i}", "stratum": "jar", "stars": 20, "language": "Python",
             "pushed_days_ago": 14, "readme": "# test data"} for i in range(40)]
    rows += [{"full_name": f"testdata-fake/stale-{i}", "stratum": "stale", "stars": 20, "language": "Go",
              "pushed_days_ago": 900, "readme": "# test data"} for i in range(20)]
    draw = d.new_draw({"seed": 1, "rows": rows}, ref=datetime(2026, 12, 5, tzinfo=UTC))
    path = tmp_path / "form.html"
    d.write_form(draw, path)
    return path, [r["full_name"] for r in rows]


def test_form_keeps_old_labels_and_takes_keyboard_labels(tmp_path):
    sync_api = pytest.importorskip("playwright.sync_api")
    path, names = _form(tmp_path)
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as exc:  # browser not installed
            pytest.skip(f"no Chromium for Playwright: {exc}")
        page = browser.new_page()
        external = []
        page.on("request", lambda r: external.append(r.url) if not r.url.startswith(("file:", "data:", "blob:")) else None)
        page.goto(path.as_uri())
        old = {names[0]: {"label": "DEAD", "note": "from the old form"}, "gone/repo": {"label": "COMPLETE"}}
        page.evaluate("([k, v]) => { localStorage.clear(); localStorage.setItem(k, JSON.stringify(v)); }", [KEY, old])
        page.goto("about:blank")
        page.goto(path.as_uri())   # fresh open, as the owner would after the old form
        page.wait_for_selector("#c-name")
        assert "1</b> / 60 labelled" in page.inner_html("#count")
        assert page.inner_text("#c-name") == names[1]          # opens at the first unlabelled
        page.keyboard.press("2")
        state = json.loads(page.evaluate(f"localStorage.getItem('{KEY}')"))
        assert state[names[1]]["label"] == "COMPLETE"
        assert state[names[0]] == {"label": "DEAD", "note": "from the old form"}
        assert state["gone/repo"] == {"label": "COMPLETE"}
        assert not external
        page.evaluate("localStorage.clear()")
        browser.close()
