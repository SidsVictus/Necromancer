"""The benchmark draw: fixed plan, label-blind picks, resumable stale pull, the form."""
import asyncio
import json
import sqlite3
from collections import Counter
from datetime import UTC, datetime

import httpx
import pytest

from necromancer.scripts import draw_benchmark_set as d

REF = datetime(2026, 12, 5, tzinfo=UTC)


def _base(n_jar=40, n_stale=20):
    rows = []
    for i in range(n_jar):
        rows.append({"full_name": f"base/jar-{i}", "stratum": "jar", "stars": 20, "language": "Python",
                     "pushed_days_ago": 14, "readme": "x"})
    for i in range(n_stale):
        rows.append({"full_name": f"base/stale-{i}", "stratum": "stale", "stars": 30, "language": "Go",
                     "pushed_days_ago": 900, "readme": "y"})
    return {"seed": d.BASE_SEED, "rows": rows}


# ---- the plan --------------------------------------------------------------

def test_plan_has_140_slots_numbered_after_the_first_60():
    plan = d.slot_plan()
    assert len(plan) == 140
    assert sorted(s["n"] for s in plan) == list(range(61, 201))
    assert len({s["slot"] for s in plan}) == 140
    assert Counter(s["stratum"] for s in plan) == {"jar": 20, "stale": 120}


def test_plan_weights_the_hard_bands_and_spreads_languages():
    stale = [s for s in d.slot_plan() if s["stratum"] == "stale"]
    assert Counter(s["age_band"] for s in stale) == {"6m-1y": 24, "1y-2y": 36, "2y-4y": 36, "4y-8y": 24}
    langs = Counter(s["language"] for s in stale)
    assert set(langs) == set(d.STALE_LANGUAGES) and set(langs.values()) == {10}
    assert len(langs) > len(d.V1_LANGUAGES)  # beyond the original five


def test_plan_is_reproducible_from_the_seed():
    assert d.slot_plan(7) == d.slot_plan(7)
    assert [s["slot"] for s in d.slot_plan(7)] != [s["slot"] for s in d.slot_plan(8)]


def test_first_60_are_kept_exactly():
    base = _base()
    draw = d.new_draw(base, ref=REF)
    assert [r["full_name"] for r in draw["rows"]] == [r["full_name"] for r in base["rows"]]
    for new, old in zip(draw["rows"], base["rows"]):
        assert all(new[k] == old[k] for k in old)
    assert draw["rows"][0]["n"] == 1 and draw["rows"][59]["n"] == 60
    assert draw["rows"][0]["cell"] == "jar|Python|10-50"
    assert draw["rows"][8]["cell"] == "jar|JavaScript|10-50"
    assert draw["rows"][45]["group"] == "stale 2y-4y"
    assert all(r["seed"] for r in draw["rows"])


def test_refuses_a_draw_file_that_does_not_start_with_the_60(tmp_path):
    base_path, draw_path = tmp_path / "base.json", tmp_path / "draw.json"
    base_path.write_text(json.dumps(_base()))
    draw = d.new_draw(_base(), ref=REF)
    draw["rows"][3]["full_name"] = "someone/else"
    draw_path.write_text(json.dumps(draw))
    with pytest.raises(ValueError):
        d.load_or_create(base_path, draw_path)


# ---- jar: label-blind ------------------------------------------------------

def _make_db(path, status_for):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE repos (github_id INTEGER, full_name TEXT, description TEXT, stars INTEGER, "
                "language TEXT, created_at TEXT, pushed_at TEXT, license TEXT, size_kb INTEGER, topics TEXT, "
                "readme TEXT, file_tree TEXT, deps TEXT, status TEXT, archived INTEGER)")
    gid = 0
    for lang in d.JAR_LANGUAGES:
        for lo, hi in d.STAR_BUCKETS:
            for k in range(5):
                gid += 1
                con.execute("INSERT INTO repos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (gid, f"o/{lang}-{lo}-{k}", "d", lo + k, lang, "2020-01-01 00:00:00",
                             "2026-09-12 00:00:00", "MIT", 10, "[]", "r", None, None, status_for(gid), 0))
    con.commit()
    con.close()


def test_jar_pick_ignores_status(tmp_path):
    a, b = tmp_path / "a.db", tmp_path / "b.db"
    _make_db(a, lambda g: "MAINTAINED")
    _make_db(b, lambda g: "DEAD" if g % 2 else "UNKNOWN")
    picks = []
    for db in (a, b):
        draw = d.new_draw(_base(), ref=REF)
        assert d.fill_jar(draw, db_path=db, ref=REF) == 20
        picks.append([r["full_name"] for r in draw["rows"][60:]])
        assert all("status" not in r for r in draw["rows"])
    assert picks[0] == picks[1]


def test_jar_fill_is_resumable_and_never_redraws(tmp_path):
    db = tmp_path / "a.db"
    _make_db(db, lambda g: "UNKNOWN")
    draw = d.new_draw(_base(), ref=REF)
    d.fill_jar(draw, db_path=db, ref=REF)
    before = json.dumps(draw["rows"])
    assert d.fill_jar(draw, db_path=db, ref=REF) == 0
    assert json.dumps(draw["rows"]) == before
    assert len({r["full_name"] for r in draw["rows"]}) == len(draw["rows"])


# ---- stale: against a fake GitHub ------------------------------------------

def _gh(handler):
    gh = d.GitHubAccess.from_settings(transport=httpx.MockTransport(handler), tokens=["fake-token"])
    gh.rest._min_interval = {"search": 0, "core": 0}
    gh.gql._min_interval = 0
    return gh


def _fake_github(fail_after_graphql=None, status=403):
    calls = {"graphql": 0}

    def handler(request: httpx.Request):
        assert request.headers["Authorization"] == "Bearer fake-token"
        if request.url.path == "/search/repositories":
            q = request.url.params["q"]
            lang = q.split('"')[1]
            items = [{"id": i, "full_name": f"fake/{lang}-{i}", "description": "a tool", "fork": False,
                      "archived": False, "language": lang} for i in range(1, 30)]
            items.append({"id": 99, "full_name": "fake/old", "description": "DEPRECATED, use x",
                          "fork": False, "archived": False})
            return httpx.Response(200, json={"total_count": 30, "items": items})
        if request.url.path == "/graphql":
            calls["graphql"] += 1
            if fail_after_graphql is not None and calls["graphql"] > fail_after_graphql:
                return httpx.Response(status, json={"message": "API rate limit exceeded" if status != 401 else "Bad credentials"},
                                      headers={"X-RateLimit-Remaining": "0"} if status == 403 else {})
            body = json.loads(request.content)
            assert "since" in body["variables"] and "releases" in body["query"]
            owner = body["query"].split('repository(owner: "', 1)[1].split('"', 1)[0]
            name = body["query"].split('name: "', 1)[1].split('"', 1)[0]
            return httpx.Response(200, json={"data": {"r0": {
                "databaseId": 1, "nameWithOwner": f"{owner}/{name}", "description": "a tool",
                "stargazerCount": 42, "forkCount": 3, "diskUsage": 120, "primaryLanguage": {"name": "Go"},
                "createdAt": "2018-01-01T00:00:00Z", "pushedAt": "2024-02-01T00:00:00Z",
                "isArchived": False, "isFork": False, "isEmpty": False, "hasIssuesEnabled": True,
                "licenseInfo": {"spdxId": "MIT"},
                "repositoryTopics": {"nodes": [{"topic": {"name": "cli"}}]},
                "defaultBranchRef": {"name": "main", "target": {
                    "allCommits": {"totalCount": 210}, "yearCommits": {"totalCount": 0},
                    "tree": {"entries": [{"name": "src", "type": "tree"}, {"name": "go.mod", "type": "blob"}]}}},
                "readme0": None, "readme1": {"text": "# hello\n\nA tool."},
                "dep0": {"text": "module x\n\nrequire github.com/pkg/errors v0.9.1\n"},
                "openIssues": {"totalCount": 4}, "closedIssues": {"totalCount": 20},
                "openPRs": {"totalCount": 1}, "mergedPRs": {"totalCount": 15},
                "releases": {"totalCount": 6, "nodes": [{"publishedAt": "2023-05-01T00:00:00Z"}]},
                "recentIssues": {"nodes": [{"title": "Does it still work?", "state": "OPEN",
                                            "createdAt": "2024-05-01T00:00:00Z", "closedAt": None}]},
            }, "rateLimit": {"cost": 1, "remaining": 4999, "limit": 5000,
                             "resetAt": "2030-01-01T00:00:00Z"}}})
        if request.url.path == "/rate_limit":
            return httpx.Response(200, json={"resources": {"core": {"remaining": 5000},
                                                           "search": {"remaining": 30},
                                                           "graphql": {"remaining": 5000}}})
        return httpx.Response(404)

    return handler


def test_stale_fill_snapshots_evidence_and_counts_points():
    draw = d.new_draw(_base(), ref=REF)
    gh = _gh(_fake_github())
    filled, stop = asyncio.run(d.fill_stale(draw, gh, limit=5))
    assert (filled, stop) == (5, None)
    new = [r for r in draw["rows"] if r.get("draw_round") == 2]
    assert len(new) == 5
    r = new[0]
    assert r["stratum"] == "stale" and r["slot"].startswith("v2-stale-") and r["seed"] == d.SEED
    assert r["releases_count"] == 6 and r["closed_issues"] == 20 and r["commits_last_year"] == 0
    assert r["readme_path"] == "readme.md" and r["readme"].startswith("# hello")
    assert " -> " in r["deps"]  # manifests are named by the slot language's own list
    assert r["file_tree"] == "src/, go.mod"
    assert all("DEPRECATED" not in (x.get("description") or "") for x in new)
    assert draw["github"]["graphql_points"] == 5 and draw["github"]["searches"] >= 5
    assert len(d.empty_slots(draw, "stale")) == 115


def test_raw_manifests_are_parsed_before_summarising():
    # The first draw skipped the parse, so every stale row said "no deps parsed".
    text = "module x\n\nrequire github.com/pkg/errors v0.9.1\n"
    assert d.summarize_raw_manifests({"go.mod": text}).startswith("go.mod -> github.com/pkg/errors")


@pytest.mark.parametrize("status", [401, 403, 429])
def test_stale_fill_stops_cleanly_and_keeps_what_it_has(status):
    draw = d.new_draw(_base(), ref=REF)
    gh = _gh(_fake_github(fail_after_graphql=2, status=status))
    filled, stop = asyncio.run(d.fill_stale(draw, gh))
    assert filled == 2
    assert stop and "benchmark draw" in stop
    if status == 401:
        assert "rejected the token" in stop
    assert len(d.empty_slots(draw, "stale")) == 118
    assert draw["github"]["last_stop"] == stop


def test_token_check_reports_a_rejected_token():
    gh = _gh(lambda req: httpx.Response(401, json={"message": "Bad credentials"}))
    with pytest.raises(d.GitHubStop, match="rejected the token"):
        asyncio.run(gh.check_token())


# ---- the form ----------------------------------------------------------------

def test_form_is_offline_label_blind_and_keeps_the_old_key():
    base = _base(2, 1)
    base["rows"][0]["readme"] = "evil </script><script>alert(1)</script> <!-- x"
    draw = d.new_draw(base, ref=REF)
    page = d.build_form(draw)
    assert '"storage_key": "necro_eval_labels_v1"' in page  # the old form's key
    assert 'placeholder="optional notes / why"' in page
    for label in ("MAINTAINED", "COMPLETE", "ABANDONED", "DEAD", "GENERATED"):
        assert label in page
    assert page.count("</script>") == 2  # data block + app script; the README cannot close them
    assert "<script src" not in page and "<link" not in page and "@import" not in page
    data = json.loads(page.split('id="data">', 1)[1].split("</script>", 1)[0])
    for row in data["rows"]:
        assert not {"stratum", "group", "cell", "status", "age_band", "slot"} & set(row)
