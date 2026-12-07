"""fetch / refresh / repair-dead and the store rules, on a throwaway database."""
import asyncio
import json
import random
from contextlib import contextmanager
from datetime import date, datetime

import pytest
from rich.console import Console
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from necromancer.commands.corpus import find_kind_suspects, find_loose_dead, run_fetch, run_refresh, withdraw_label
from necromancer.db.models import Base, Repo, RepoStatus
from necromancer.github.sampler import build_cells
from necromancer.github.store import apply_fetched, new_repo, parse_github_dt

QUIET = Console(quiet=True)
STRATA = [("fresh", 0, 90), ("recent", 90, 365), ("quiet", 365, 1095), ("dormant", 1095, None)]


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'c.db'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)

    @contextmanager
    def factory():
        s = Session()
        try:
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise
        finally:
            s.close()

    yield factory
    engine.dispose()


def fetched(gid, name, **over):
    """What GraphQLClient.fetch_many returns for one repo."""
    out = {
        "github_id": gid, "full_name": name, "description": "does a thing", "homepage": None,
        "stars": 33, "forks": 2, "is_fork": False, "archived": False, "size_kb": 400,
        "created_at": "2018-01-01T00:00:00Z", "pushed_at": "2022-05-05T00:00:00Z",
        "language": "Python", "license": "MIT", "topics": ["cli"], "default_branch": "main",
        "readme": "# New readme", "readme_path": "README.md", "file_tree": "src/, setup.py",
        "deps": json.dumps({"requirements.txt": "requests>=2\n"}),
        "open_issues": 0, "closed_issues": 4, "open_prs": 0, "merged_prs": 3,
        "releases_count": 0, "last_release_at": None, "commits_last_year": 0, "total_commits": 77,
        "recent_issues": [{"title": "x", "state": "CLOSED", "created": "2021-01-01", "closed": None}],
    }
    out.update(over)
    return out


class FakeGql:
    def __init__(self, answers=None, cost=1):
        self.answers = answers or {}
        self.cost = cost
        self.calls = 0
        self.total_cost = 0
        self.last_cost = None
        self.remaining = 5000
        self.batches = []

    async def fetch_many(self, targets):
        self.calls += 1
        self.total_cost += self.cost
        self.last_cost = self.cost
        self.remaining -= self.cost
        self.batches.append(targets)
        return [self.answers.get(f"{o}/{n}") for o, n, _ in targets]


class TestStore:
    def test_new_row_is_unknown_and_tagged(self):
        repo = new_repo(fetched(1, "a/b"), stratum="Python|10..50|quiet")
        assert repo.status == RepoStatus.UNKNOWN and repo.source == "sampler"
        assert repo.sample_stratum == "Python|10..50|quiet"
        assert repo.closed_issues == 4 and repo.total_commits == 77 and repo.releases_count == 0
        assert json.loads(repo.deps) == {"requirements.txt": {"dependencies": {"requests": "requests>=2"}}}
        assert repo.pushed_at == datetime(2022, 5, 5) and repo.evidence_fetched_at is not None

    def test_never_overwrites_text_with_nothing(self):
        repo = Repo(github_id=1, full_name="a/b", readme="old readme", file_tree="old/", description="old")
        apply_fetched(repo, fetched(1, "a/b", readme=None, readme_path=None, file_tree=None, description=None, deps=None))
        assert (repo.readme, repo.file_tree, repo.description) == ("old readme", "old/", "old")

    def test_unfetched_counts_stay_none(self):
        repo = Repo(github_id=1, full_name="a/b")
        apply_fetched(repo, fetched(1, "a/b", open_issues=None, closed_issues=None, recent_issues=None))
        assert repo.open_issues is None and repo.closed_issues is None and repo.recent_issues is None

    def test_dates_are_naive_utc(self):
        assert parse_github_dt("2024-02-03T04:05:06Z") == datetime(2024, 2, 3, 4, 5, 6)
        assert parse_github_dt(None) is None and parse_github_dt("nonsense") is None


class TestRefresh:
    def _seed(self, db):
        with db() as s:
            s.add_all([
                Repo(github_id=1, full_name="a/one", language="Python", readme="kept readme"),
                Repo(github_id=2, full_name="a/two", language="Go"),
                Repo(github_id=3, full_name="a/gone", language="Rust"),
                Repo(github_id=4, full_name="a/renamed", language="Go"),
                Repo(github_id=5, full_name="a/done", language="Go", evidence_fetched_at=datetime(2026, 1, 1)),
            ])

    def test_backfills_and_reports(self, db):
        self._seed(db)
        gql = FakeGql({
            "a/one": fetched(1, "a/one", readme=None, readme_path=None),
            "a/two": fetched(2, "a/two", language="Go"),
            "a/renamed": fetched(999, "someone/else"),
            "a/done": fetched(5, "a/done"),
        })
        stats = asyncio.run(run_refresh(gql=gql, batch_size=2, session_factory=db, out=QUIET))
        assert stats.refreshed == 2
        assert stats.gone == ["a/gone"] and stats.mismatched == ["a/renamed"]
        assert stats.gql.points == 2 and stats.gql.first_cost == 1 and stats.gql.first_batch == 2
        assert sum(len(b) for b in gql.batches) == 4  # a/done already had evidence
        with db() as s:
            one = s.scalar(select(Repo).where(Repo.github_id == 1))
            assert one.readme == "kept readme" and one.total_commits == 77 and one.file_tree == "src/, setup.py"
            assert s.scalar(select(Repo).where(Repo.github_id == 4)).evidence_fetched_at is None

    def test_resumes_where_it_stopped(self, db):
        self._seed(db)
        gql = FakeGql({n: fetched(i, n) for i, n in [(1, "a/one"), (2, "a/two")]})
        asyncio.run(run_refresh(gql=gql, limit=2, session_factory=db, out=QUIET))
        gql2 = FakeGql()
        asyncio.run(run_refresh(gql=gql2, session_factory=db, out=QUIET))
        assert [t[1] for t in gql2.batches[0]] == ["gone", "renamed"]

    def test_all_redoes_everything(self, db):
        self._seed(db)
        gql = FakeGql()
        asyncio.run(run_refresh(gql=gql, only_missing=False, batch_size=10, session_factory=db, out=QUIET))
        assert len(gql.batches[0]) == 5


class FakeRest:
    def __init__(self, pool):
        self.pool = pool  # list of search items
        self.queries = []

    async def search_repos(self, query, per_page=100, page=1, sort=None, order="desc"):
        assert sort is None
        self.queries.append(query)
        items = self.pool[(page - 1) * 100: page * 100]
        return {"total_count": len(self.pool), "items": items}


class TestFetch:
    def test_fills_cells_and_is_idempotent(self, db):
        with db() as s:
            s.add(Repo(github_id=100, full_name="o/existing", language="Go"))
        pool = [{"id": 100 + i, "full_name": f"o/r{i}", "fork": False} for i in range(30)]
        answers = {f"o/r{i}": fetched(100 + i, f"o/r{i}", language="Go") for i in range(30)}
        answers["o/r3"] = None                                   # deleted since the search
        answers["o/r4"] = fetched(104, "o/r4", is_fork=True)       # forks are skipped
        cells = build_cells(["Go"], [(10, 50)], STRATA, ["dormant"])
        gql = FakeGql(answers)

        stats = asyncio.run(run_fetch(cells, 6, rest=FakeRest(pool), gql=gql, rng=random.Random(3),
                                      today=date(2026, 12, 5), batch_size=4, session_factory=db, out=QUIET))
        assert stats.added == {"dormant": 6}
        with db() as s:
            rows = s.scalars(select(Repo).where(Repo.sample_stratum == "Go|10..50|dormant")).all()
            assert len(rows) == 6
            assert all(r.status == RepoStatus.UNKNOWN and r.source == "sampler" for r in rows)
            assert 100 not in {r.github_id for r in rows} and 104 not in {r.github_id for r in rows}
            assert all(r.evidence_fetched_at for r in rows)

        rest2 = FakeRest(pool)
        again = asyncio.run(run_fetch(cells, 6, rest=rest2, gql=FakeGql(answers), rng=random.Random(4),
                                      today=date(2026, 12, 5), session_factory=db, out=QUIET))
        assert again.added == {} and again.cells_skipped == 1 and rest2.queries == []

        more = asyncio.run(run_fetch(cells, 8, rest=FakeRest(pool), gql=FakeGql(answers), rng=random.Random(5),
                                     today=date(2026, 12, 5), session_factory=db, out=QUIET))
        assert more.added == {"dormant": 2}

    def test_language_is_passed_through_to_manifests(self, db):
        pool = [{"id": 1, "full_name": "o/z", "fork": False}]
        gql = FakeGql({"o/z": fetched(1, "o/z", language="Zig")})
        cells = build_cells(["Zig"], [(10, 50)], STRATA, ["fresh"])
        asyncio.run(run_fetch(cells, 1, rest=FakeRest(pool), gql=gql, rng=random.Random(0),
                              today=date(2026, 12, 5), session_factory=db, out=QUIET))
        assert gql.batches[0] == [("o", "z", "Zig")]


class TestRepairDead:
    def test_finds_only_rows_the_loose_patterns_made(self, db):
        with db() as s:
            s.add_all([
                Repo(github_id=1, full_name="a/loose", status="DEAD", classified_by="legacy",
                     readme="If wifi is available it can use that instead."),
                Repo(github_id=2, full_name="a/real", status="DEAD", classified_by="legacy",
                     readme="This project is deprecated. Use x instead."),
                Repo(github_id=3, full_name="a/archived", status="DEAD", archived=True,
                     readme="moved to elsewhere"),
                Repo(github_id=4, full_name="a/llm", status="DEAD", classified_by="nim:some-model",
                     readme="replaced by y"),
                Repo(github_id=5, full_name="a/alive", status="MAINTAINED", classified_by="legacy",
                     readme="moved to beta"),
            ])
        with db() as s:
            assert [r.full_name for r in find_loose_dead(s)] == ["a/loose"]


class TestRepairKinds:
    FEED = dict(description="Free V2ray configs, updating every 15 minutes", readme="# configs")

    def test_only_unchecked_eligible_labels_are_suspects(self, db):
        with db() as s:
            s.add_all([
                Repo(github_id=1, full_name="a/v2ray-configs", status="MAINTAINED", classified_by="legacy", **self.FEED),
                Repo(github_id=2, full_name="b/v2ray-configs", status="COMPLETE", classified_by=None, **self.FEED),
                Repo(github_id=3, full_name="c/v2ray-configs", status="MAINTAINED", classified_by="gemini:some-model",
                     **self.FEED),
                Repo(github_id=4, full_name="d/v2ray-configs", status="MAINTAINED", classified_by="maintainer",
                     **self.FEED),
                Repo(github_id=5, full_name="e/v2ray-configs", status="UNKNOWN", **self.FEED),
                Repo(github_id=6, full_name="f/v2ray-configs", status="GENERATED", classified_by="legacy", **self.FEED),
                Repo(github_id=7, full_name="g/real-tool", status="MAINTAINED", classified_by="legacy",
                     description="A pager for the terminal", readme="# real-tool. " + "It pages text. " * 20),
            ])
        with db() as s:
            hits = find_kind_suspects(s)
            assert [r.full_name for r, _ in hits] == ["a/v2ray-configs", "b/v2ray-configs"]
            assert {f.kind for _, f in hits} == {"data_feed"}

    def test_withdrawing_leaves_no_trace_of_the_old_verdict(self, db):
        with db() as s:
            s.add(Repo(github_id=1, full_name="a/v2ray-configs", status="MAINTAINED", classified_by="legacy",
                       reason="pushed recently", confidence=0.9, prompt_version="v1",
                       analyzed_at=datetime(2026, 9, 1), **self.FEED))
        with db() as s:
            for repo, _ in find_kind_suspects(s):
                withdraw_label(repo)
        with db() as s:
            repo = s.scalars(select(Repo)).one()
            assert repo.status == RepoStatus.UNKNOWN.value
            assert (repo.classified_by, repo.reason, repo.confidence, repo.prompt_version, repo.analyzed_at) == (None,) * 5
            assert find_kind_suspects(s) == []

    def test_a_withdrawn_row_is_picked_up_by_classify(self, db):
        from necromancer.commands.classify import ClassifyOptions, select_queue

        with db() as s:
            s.add(Repo(github_id=1, full_name="a/v2ray-configs", status="MAINTAINED", classified_by="legacy", **self.FEED))
        with db() as s:
            assert select_queue(s, ClassifyOptions()) == []
            for repo, _ in find_kind_suspects(s):
                withdraw_label(repo)
        with db() as s:
            assert len(select_queue(s, ClassifyOptions())) == 1


class TestCommandWiring:
    def test_commands_are_registered(self):
        import typer
        from typer.main import get_command

        from necromancer.commands import corpus

        app = typer.Typer()
        corpus.register(app)
        names = set(get_command(app).commands)
        assert {"fetch", "refresh", "repair-dead", "repair-kinds"} <= names

    def test_dead_token_is_one_message_and_exit_2(self, capsys):
        import typer

        from necromancer.commands.corpus import _run_safely
        from necromancer.github.client import TOKEN_REJECTED_MESSAGE, TokenRejectedError

        async def go():
            raise TokenRejectedError()

        with pytest.raises(typer.Exit) as exc:
            _run_safely(go, "refresh")
        assert exc.value.exit_code == 2
        assert TOKEN_REJECTED_MESSAGE in capsys.readouterr().out

    def test_rate_limit_says_how_to_resume(self, capsys):
        import typer

        from necromancer.commands.corpus import _run_safely
        from necromancer.github.client import RateLimitError

        async def go():
            raise RateLimitError("GraphQL budget down to 3 points", reset_at=1_900_000_000)

        with pytest.raises(typer.Exit) as exc:
            _run_safely(go, "fetch")
        assert exc.value.exit_code == 3
        assert "necromancer fetch" in capsys.readouterr().out
