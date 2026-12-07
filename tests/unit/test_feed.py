"""Daily picks: six a day, eligible only, spread out, never padded, idempotent, deterministic."""
import os
import tempfile
from datetime import date

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from necromancer.db.models import Base, DailyFeed, Domain, Repo, RepoStatus, ShownLog
from necromancer.resurfacing.picks import Candidate, build_day, build_range, choose, picks_for, shelves

DAY = date(2027, 1, 10)
LANGS = ["Python", "Go", "Rust", "TypeScript", "JavaScript", "C", "Zig"]


def add_repos(session, n, *, start=1, status=RepoStatus.MAINTAINED, langs=LANGS, domains=None, score=None,
              archived=False, **kw):
    out = []
    for i in range(start, start + n):
        r = Repo(
            github_id=i, full_name=f"owner{i}/repo{i}", description=f"Project number {i} does things",
            stars=20, language=langs[i % len(langs)], status=status, archived=archived,
            domain_id=(domains[i % len(domains)] if domains else None),
            quality_score=(score if score is not None else round(0.3 + (i % 70) / 100, 3)), **kw,
        )
        session.add(r)
        out.append(r)
    session.commit()
    return out


def make_domains(session, k):
    ds = [Domain(cluster_id=i, name=f"Domain {i}", slug=f"domain-{i}") for i in range(k)]
    session.add_all(ds)
    session.commit()
    return [d.id for d in ds]


def test_six_a_day_one_lead(tmp_db):
    add_repos(tmp_db, 40)
    picks, built = build_day(tmp_db, DAY)
    assert built and len(picks) == 6
    assert [s for s, _ in picks] == ["lead"] + ["pick"] * 5
    rows = tmp_db.scalars(select(DailyFeed).order_by(DailyFeed.rank)).all()
    assert [r.rank for r in rows] == [1, 2, 3, 4, 5, 6]
    assert all(r.stars_at_feature == 20 and r.blurb for r in rows)
    assert tmp_db.scalar(select(func.count()).select_from(ShownLog)) == 6
    # The lead is the best-made of the six.
    scores = [r.quality_score for _, r in picks]
    assert scores[0] == max(scores)


def test_only_eligible(tmp_db):
    add_repos(tmp_db, 3)
    add_repos(tmp_db, 10, start=100, status=RepoStatus.UNKNOWN)
    add_repos(tmp_db, 10, start=200, status=RepoStatus.ABANDONED)
    add_repos(tmp_db, 10, start=300, status=RepoStatus.GENERATED)
    add_repos(tmp_db, 10, start=400, status=RepoStatus.COMPLETE, archived=True)
    picks, _ = build_day(tmp_db, DAY)
    assert len(picks) == 3
    assert all(r.status in (RepoStatus.MAINTAINED.value, RepoStatus.COMPLETE.value) and not r.archived for _, r in picks)


def test_never_pads_a_short_day(tmp_db):
    add_repos(tmp_db, 4)
    picks, _ = build_day(tmp_db, DAY)
    assert len(picks) == 4
    picks, _ = build_day(tmp_db, date(2027, 1, 11))
    assert picks == []


def test_spread_across_languages_and_domains(tmp_db):
    doms = make_domains(tmp_db, 6)
    # 7 languages and 6 domains on coprime cycles, so every pairing exists.
    add_repos(tmp_db, 84, domains=doms)
    picks, _ = build_day(tmp_db, DAY)
    assert len({r.language for _, r in picks}) == 6
    assert len({r.domain_id for _, r in picks}) == 6


def test_works_with_no_domains_and_one_language(tmp_db):
    add_repos(tmp_db, 20, langs=["Python"])
    picks, _ = build_day(tmp_db, DAY)
    assert len(picks) == 6


def test_idempotent(tmp_db):
    add_repos(tmp_db, 40)
    first, built1 = build_day(tmp_db, DAY)
    second, built2 = build_day(tmp_db, DAY)
    assert built1 and not built2
    assert [r.id for _, r in first] == [r.id for _, r in second]
    assert tmp_db.scalar(select(func.count()).select_from(DailyFeed)) == 6
    assert tmp_db.scalar(select(func.count()).select_from(ShownLog)) == 6


@pytest.fixture
def second_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()
    engine.dispose()
    os.unlink(path)


def test_same_date_same_picks_in_another_database(tmp_db, second_db):
    add_repos(tmp_db, 60)
    add_repos(second_db, 60)
    a = [r.full_name for _, r in build_range(tmp_db, DAY, 3) and picks_for(tmp_db, DAY + (DAY - DAY))]
    b = [r.full_name for _, r in build_range(second_db, DAY, 3) and picks_for(second_db, DAY)]
    assert a == b
    assert [r.full_name for _, r in picks_for(tmp_db, date(2027, 1, 12))] == \
        [r.full_name for _, r in picks_for(second_db, date(2027, 1, 12))]


def test_choose_is_deterministic_and_not_just_the_top_six():
    pool = [Candidate(i, round(1 - i / 200, 3), LANGS[i % 7], None) for i in range(200)]
    assert choose(pool, DAY, 6) == choose(list(reversed(pool)), DAY, 6)
    top6 = {c.id for c in sorted(pool, key=lambda c: -c.score)[:6]}
    sets = [{c.id for c in choose(pool, date(2027, 1, d), 6)} for d in range(1, 8)]
    assert any(s != top6 for s in sets)
    assert len({frozenset(s) for s in sets}) > 1  # the date changes the draw


def test_better_made_repos_come_up_more_often():
    pool = [Candidate(i, 0.95 if i < 50 else 0.3, LANGS[i % 7], None) for i in range(200)]
    good = sum(c.id < 50 for d in range(1, 31) for c in choose(pool, date(2027, 3, d), 6))
    assert good > 0.7 * 180


def test_unscored_repos_still_count():
    pool = [Candidate(i, None, LANGS[i % 7], None) for i in range(10)]
    assert len(choose(pool, DAY, 6)) == 6


def test_shelves_up_to_six_per_domain_and_weekly(tmp_db):
    doms = make_domains(tmp_db, 3)
    add_repos(tmp_db, 90, domains=doms)
    add_repos(tmp_db, 5, start=500)  # no domain: on no shelf
    s1 = shelves(tmp_db, DAY)
    assert set(s1) == {"domain-0", "domain-1", "domain-2"}
    assert all(len(v) == 6 for v in s1.values())
    ids = lambda sh: {k: [r.id for r in v] for k, v in sh.items()}  # noqa: E731
    # 10 January 2027 is a Sunday: the 9th is the same ISO week, the 11th starts the next.
    assert ids(shelves(tmp_db, date(2027, 1, 9))) == ids(s1)
    assert ids(shelves(tmp_db, date(2027, 1, 11))) != ids(s1)
    # Shelves are not daily picks: nothing logged.
    assert tmp_db.scalar(select(func.count()).select_from(ShownLog)) == 0


def test_shelves_with_no_domains(tmp_db):
    add_repos(tmp_db, 10)
    assert shelves(tmp_db, DAY) == {}
