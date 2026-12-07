"""necromancer status: numbers counted from the database, and the STATE.md they make."""
from datetime import date, datetime

from necromancer.db.models import Domain, Repo, RepoStatus
from necromancer.export.state import collect, render_markdown, render_text
from necromancer.resurfacing.picks import build_range

TODAY = date(2026, 12, 5)


def test_status_counts(tmp_db):
    d = Domain(cluster_id=1, name="Tools", slug="tools")
    tmp_db.add(d)
    tmp_db.commit()
    for i in range(20):
        tmp_db.add(Repo(github_id=i + 1, full_name=f"o/r{i}", language=["Go", "Rust"][i % 2], stars=5,
                        status=RepoStatus.MAINTAINED if i < 12 else RepoStatus.UNKNOWN, archived=False,
                        pushed_at=datetime(2026, 9, 12) if i < 15 else datetime(2022, 1, 1),
                        domain_id=d.id if i < 4 else None, embedding_id=f"e{i}" if i < 7 else None))
    tmp_db.commit()
    build_range(tmp_db, TODAY, 3)
    s = collect(tmp_db, TODAY)
    assert s["repos"] == 20 and s["eligible"] == 12
    assert dict(s["by_status"]) == {"MAINTAINED": 12, "UNKNOWN": 8}
    assert dict(s["by_language"]) == {"Go": 10, "Rust": 10}
    push = dict(s["by_push"])
    assert sum(push.values()) == 20 and any(k.startswith("fresh") and v == 15 for k, v in push.items())
    assert dict(s["filled"])["embedded"] == 7
    assert s["domains"] == 1 and s["domains_with_eligible"] == 1 and s["eligible_without_domain"] == 8
    # 12 eligible: two full days, then nothing left for the third (never padded).
    assert s["days_picked"] == 1 and s["days_ahead"] == 1 and s["pick_rows"] == 12
    assert s["pool_left"] == 0 and s["pool_days_left"] == 0

    text = render_text(s)
    assert "Repos: 20" in text and "Pool left before repeats" in text
    md = render_markdown(s, generated="2026-12-05 01:00 UTC")
    assert md.startswith("# Necromancer state") and "Do not edit by hand" in md
    assert "| MAINTAINED | 12 | 60.0% |" in md


def test_a_push_made_today_counts_as_fresh(tmp_db):
    tmp_db.add(Repo(github_id=1, full_name="o/today", language="Go", stars=5, status=RepoStatus.UNKNOWN,
                    archived=False, pushed_at=datetime(2026, 12, 5, 6, 30)))
    tmp_db.add(Repo(github_id=2, full_name="o/none", language="Go", stars=5, status=RepoStatus.UNKNOWN,
                    archived=False, pushed_at=None))
    tmp_db.commit()
    push = dict(collect(tmp_db, TODAY)["by_push"])
    assert sum(push.values()) == 2
    assert any(k.startswith("fresh") and v == 1 for k, v in push.items()) and push["no push date"] == 1


def test_status_on_an_empty_database(tmp_db):
    s = collect(tmp_db, TODAY)
    assert s["repos"] == 0 and s["newest_pick_day"] is None
    assert "Repos: 0" in render_text(s)
    render_markdown(s)
