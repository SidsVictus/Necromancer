"""Shown log: no repeat inside 180 days, repeats allowed after, future picks can be cleared."""
from contextlib import contextmanager
from datetime import date, datetime, timedelta

from sqlalchemy import func, select

from necromancer.db.models import DailyFeed, Repo, RepoStatus, ShownLog
from necromancer.resurfacing import shown_filter
from necromancer.resurfacing.picks import build_day, clear_from, picks_for, recently_shown

DAY = date(2027, 2, 1)


def add_six(session):
    for i in range(6):
        session.add(Repo(github_id=i + 1, full_name=f"o/r{i}", language=f"L{i}", stars=1,
                         status=RepoStatus.MAINTAINED, archived=False, quality_score=0.8))
    session.commit()


def test_no_repeat_inside_180_days(tmp_db):
    add_six(tmp_db)
    assert len(build_day(tmp_db, DAY)[0]) == 6
    assert build_day(tmp_db, DAY + timedelta(days=1))[0] == []
    assert build_day(tmp_db, DAY + timedelta(days=179))[0] == []


def test_repeat_allowed_after_180_days(tmp_db):
    add_six(tmp_db)
    first = {r.id for _, r in build_day(tmp_db, DAY)[0]}
    again = {r.id for _, r in build_day(tmp_db, DAY + timedelta(days=180))[0]}
    assert again == first
    # Two rows per repo in the log now: repeats are allowed after the window.
    assert tmp_db.scalar(select(func.count()).select_from(ShownLog)) == 12


def test_window_holds_both_ways_for_a_schedule_built_out_of_order(tmp_db):
    add_six(tmp_db)
    build_day(tmp_db, DAY + timedelta(days=30))
    assert build_day(tmp_db, DAY)[0] == []
    assert recently_shown(tmp_db, DAY) == {r.id for r in tmp_db.scalars(select(Repo))}


def test_clear_removes_future_only(tmp_db):
    for i in range(30):
        tmp_db.add(Repo(github_id=i + 1, full_name=f"o/r{i}", language=f"L{i % 6}", stars=1,
                        status=RepoStatus.MAINTAINED, archived=False, quality_score=0.5))
    tmp_db.commit()
    today = DAY
    for k in range(-1, 3):
        build_day(tmp_db, today + timedelta(days=k))
    out = clear_from(tmp_db, today - timedelta(days=5), today=today)
    assert out["from"] == today + timedelta(days=1)
    assert out["feed_rows"] == 12 and out["shown_rows"] == 12
    assert len(picks_for(tmp_db, today)) == 6
    assert len(picks_for(tmp_db, today - timedelta(days=1))) == 6
    assert picks_for(tmp_db, today + timedelta(days=1)) == []
    # The cleared days can be built again.
    assert len(build_day(tmp_db, today + timedelta(days=1))[0]) == 6
    assert tmp_db.scalar(select(func.count()).select_from(DailyFeed)) == 18


def test_shown_filter_helpers_use_naive_dates(tmp_db, monkeypatch):
    add_six(tmp_db)

    @contextmanager
    def fake_session():
        yield tmp_db
        tmp_db.commit()

    monkeypatch.setattr(shown_filter, "get_session", fake_session)
    ids = [r.id for r in tmp_db.scalars(select(Repo))]
    shown_filter.record_shown(ids[:2], None, day=DAY)
    shown_filter.record_shown(ids[:2], None, day=DAY)  # same day again: no duplicate, no error
    assert tmp_db.scalar(select(func.count()).select_from(ShownLog)) == 2
    assert tmp_db.scalars(select(ShownLog.shown_date)).first() == datetime(2027, 2, 1)
    assert shown_filter.get_unshown_pool(ids, day=DAY + timedelta(days=10)) == ids[2:]
    assert shown_filter.get_unshown_pool(ids, day=DAY + timedelta(days=180)) == ids
