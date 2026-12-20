"""``necromancer classify`` on a throwaway database with fake providers."""
import asyncio
import json
from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from necromancer.agents.archivist import PROMPT_VERSION, Archivist, ArchivistResult
from necromancer.agents.providers import AllProvidersParked, Completion, LLMProvider
from necromancer.commands.classify import (
    ClassifyOptions,
    ClassifyRun,
    Tally,
    _main,
    dry_run,
    save_result,
    select_queue,
)
from necromancer.db.models import Base, Repo, RepoStatus

GOOD_README = "# Tool\n\n## Install\n\npip install tool\n\n## Usage\n\nRun tool on a file and get JSON back. " * 2


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'necro.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    yield factory
    engine.dispose()


def add(factory, **fields):
    base = dict(github_id=fields.get("id", 0) + 1000, full_name="o/r", description="A tool", stars=10,
                language="Python", license="MIT", deps='{"requirements.txt": {"dependencies": {"x": "1"}}}',
                readme=GOOD_README, size_kb=500, status=RepoStatus.UNKNOWN)
    base.update(fields)
    with factory() as s:
        s.add(Repo(**base))
        s.commit()


def get(factory, repo_id) -> Repo:
    with factory() as s:
        return s.get(Repo, repo_id)


class Scripted(LLMProvider):
    """Answers per repository name: a JSON verdict, an exception, or 'parked'."""

    name, model = "fake", "m1"

    def __init__(self, answers: dict, default=None):
        self.answers = answers
        self.default = default or '{"verdict": "ELIGIBLE", "status": "MAINTAINED", "reason": "ok", ' \
                                  '"summary": "Does a thing.", "category": "tool", "audience": "devs", "confidence": 0.7}'
        self.calls: list[str] = []

    async def complete(self, prompt):
        name = prompt.split("Name: ", 1)[1].split("\n", 1)[0]
        self.calls.append(name)
        item = self.answers.get(name, self.default)
        if isinstance(item, Exception):
            raise item
        return Completion(text=item, provider=self.name, model=self.model)


def quiet(_line):
    pass


async def run(factory, provider, **opts):
    options = ClassifyOptions(**opts)
    with factory() as s:
        ids = select_queue(s, options)
    runner = ClassifyRun(options, Archivist(provider), factory, out=quiet)
    return await runner.run(ids), runner


# -- picking rows -----------------------------------------------------------------------

def test_queue_rules(db):
    add(db, id=1, full_name="o/fresh")
    add(db, id=2, full_name="o/failed-once", classify_attempts=1, last_error="x")
    add(db, id=3, full_name="o/failed-thrice", classify_attempts=3)
    add(db, id=4, full_name="o/legacy", classified_by="legacy", status=RepoStatus.MAINTAINED)
    add(db, id=5, full_name="o/done", classified_by="fake:m1", status=RepoStatus.COMPLETE, classify_attempts=1)
    with db() as s:
        assert select_queue(s, ClassifyOptions()) == [1]
        assert select_queue(s, ClassifyOptions(retry_failed=True)) == [1, 2]
        assert select_queue(s, ClassifyOptions(retry_failed=True, max_attempts=4)) == [1, 2, 3]
        assert select_queue(s, ClassifyOptions(reclassify_legacy=True)) == [1, 4]
        assert select_queue(s, ClassifyOptions(retry_failed=True, reclassify_legacy=True, limit=2)) == [1, 2]


def test_queue_order_oldest_push_puts_unknown_dates_last(db):
    add(db, id=1, full_name="o/new", pushed_at=datetime(2026, 9, 1))
    add(db, id=2, full_name="o/none", pushed_at=None)
    add(db, id=3, full_name="o/old", pushed_at=datetime(2019, 1, 1))
    with db() as s:
        assert select_queue(s, ClassifyOptions(order="oldest-push")) == [3, 1, 2]
        assert select_queue(s, ClassifyOptions(order="newest-push")) == [1, 3, 2]
        with pytest.raises(ValueError):
            select_queue(s, ClassifyOptions(order="stars"))


def test_queue_takes_named_repos_first_in_file_order(db, tmp_path):
    for i, name in enumerate(["o/a", "o/b", "o/c", "o/d"], 1):
        add(db, id=i, full_name=name)
    add(db, id=5, full_name="o/done", classified_by="local:m", status=RepoStatus.MAINTAINED)
    first = tmp_path / "first.txt"
    first.write_text("# unsure first\nO/C\no/done\no/missing\no/a\n", encoding="utf-8")
    with db() as s:
        assert select_queue(s, ClassifyOptions(first=str(first))) == [3, 1, 2, 4]
        assert select_queue(s, ClassifyOptions(first=str(first), limit=3)) == [3, 1, 2]
        assert select_queue(s, ClassifyOptions(first=str(tmp_path / "gone.txt"))) == [1, 2, 3, 4]


# -- writing rows ----------------------------------------------------------------------

async def test_success_writes_every_field(db):
    add(db, id=1, full_name="o/tool")
    tally, _ = await run(db, Scripted({}))
    row = get(db, 1)
    assert row.status == RepoStatus.MAINTAINED
    assert row.classified_by == "fake:m1"
    assert row.prompt_version == PROMPT_VERSION
    assert (row.reason, row.summary, row.category, row.audience, row.confidence) == (
        "ok", "Does a thing.", "tool", "devs", 0.7)
    assert row.analyzed_at is not None and row.last_attempt_at is not None
    assert row.classify_attempts == 1 and row.last_error is None
    assert tally.done == 1 and tally.statuses["MAINTAINED"] == 1


async def test_failure_is_counted_and_never_looks_judged(db):
    add(db, id=1, full_name="o/contradiction")
    add(db, id=2, full_name="o/broken")
    add(db, id=3, full_name="o/legacy", classified_by="legacy", status=RepoStatus.MAINTAINED)
    provider = Scripted({
        "o/contradiction": '{"verdict": "ELIGIBLE", "status": "DEAD", "reason": "?"}',
        "o/broken": RuntimeError("socket closed"),
        "o/legacy": "not json at all",
    })
    tally, _ = await run(db, provider, reclassify_legacy=True)
    for repo_id in (1, 2, 3):
        row = get(db, repo_id)
        assert row.classify_attempts == 1
        assert row.analyzed_at is None
        assert row.last_attempt_at is not None
    assert get(db, 1).status == RepoStatus.UNKNOWN and get(db, 1).classified_by is None
    assert "fake:m1: contradictory answer: ELIGIBLE with DEAD" in get(db, 1).last_error
    assert "socket closed" in get(db, 2).last_error
    # A failed re-judge keeps the old label.
    legacy = get(db, 3)
    assert (legacy.status, legacy.classified_by) == (RepoStatus.MAINTAINED, "legacy")
    assert "unparseable" in legacy.last_error
    assert tally.failed == 3 and tally.done == 3


async def test_resume_and_retry_failed(db):
    for i in range(1, 5):
        add(db, id=i, full_name=f"o/r{i}")
    provider = Scripted({"o/r3": RuntimeError("blip")})
    await run(db, provider)
    assert provider.calls == ["o/r1", "o/r2", "o/r3", "o/r4"]

    # A second run has nothing new to do.
    provider.calls.clear()
    tally, _ = await run(db, provider)
    assert provider.calls == [] and tally.total == 0

    # --retry-failed takes the failure again; this time it works.
    provider.answers = {}
    tally, _ = await run(db, provider, retry_failed=True)
    assert provider.calls == ["o/r3"]
    row = get(db, 3)
    assert row.status == RepoStatus.MAINTAINED and row.classify_attempts == 2 and row.last_error is None


async def test_max_attempts_stops_retrying(db):
    add(db, id=1, full_name="o/flaky")
    provider = Scripted({"o/flaky": RuntimeError("nope")})
    for _ in range(4):
        await run(db, provider, retry_failed=True, max_attempts=2)
    assert len(provider.calls) == 2
    assert get(db, 1).classify_attempts == 2


async def test_crash_mid_run_keeps_finished_rows(db):
    for i in range(1, 5):
        add(db, id=i, full_name=f"o/r{i}")

    class Crashing(Archivist):
        async def classify(self, repo):
            if repo.full_name == "o/r3":
                raise SystemError("power cut")
            return await super().classify(repo)

    options = ClassifyOptions()
    with db() as s:
        ids = select_queue(s, options)
    with pytest.raises(SystemError):
        await ClassifyRun(options, Crashing(Scripted({})), db, out=quiet).run(ids)
    assert [get(db, i).classified_by for i in (1, 2, 3, 4)] == ["fake:m1", "fake:m1", None, None]
    assert get(db, 3).classify_attempts == 0   # never reached the database

    provider = Scripted({})
    await run(db, provider)
    assert provider.calls == ["o/r3", "o/r4"]


async def test_tally_counts_generated_and_heuristic(db):
    add(db, id=1, full_name="o/list", readme="\n".join(f"- [p{i}](https://x.org/{i})" for i in range(80)))
    add(db, id=2, full_name="o/archived", archived=True)
    add(db, id=3, full_name="o/feed")
    provider = Scripted({"o/feed": '{"verdict": "INELIGIBLE", "status": "GENERATED", "reason": "bot"}'})
    tally, _ = await run(db, provider)
    assert tally.statuses["GENERATED"] == 2
    assert tally.statuses["DEAD"] == 1
    assert tally.ineligible == 3 and tally.eligible == 0 and tally.failed == 0
    assert tally.heuristic == 2
    assert provider.calls == ["o/feed"]
    assert get(db, 1).classified_by == "heuristic" and get(db, 1).prompt_version is None
    assert "G2" in tally.line()


async def test_all_providers_parked_stops_without_counting(db):
    add(db, id=1, full_name="o/a")
    add(db, id=2, full_name="o/b")
    provider = Scripted({"o/a": AllProvidersParked("every provider is parked", 4000)})
    tally, runner = await run(db, provider)
    assert runner.deferred and tally.done == 0
    assert provider.calls == ["o/a"]
    assert get(db, 1).classify_attempts == 0 and get(db, 1).last_error is None
    assert "parked" in tally.stopped_reason


async def test_stop_finishes_the_row_in_flight_then_stops(db):
    for i in range(1, 6):
        add(db, id=i, full_name=f"o/r{i}")
    options = ClassifyOptions()
    with db() as s:
        ids = select_queue(s, options)
    runner = ClassifyRun(options, Archivist(Scripted({})), db, out=lambda line: runner.stop.set())
    tally = await runner.run(ids)
    assert tally.done == 1
    assert get(db, 1).classified_by == "fake:m1" and get(db, 2).classified_by is None


async def test_concurrency_does_each_row_once(db):
    for i in range(1, 11):
        add(db, id=i, full_name=f"o/r{i}")

    class Slow(Scripted):
        async def complete(self, prompt):
            await asyncio.sleep(0.01)
            return await super().complete(prompt)

    provider = Slow({})
    tally, _ = await run(db, provider, concurrency=4)
    assert sorted(provider.calls) == sorted(f"o/r{i}" for i in range(1, 11))
    assert tally.done == 10
    assert all(get(db, i).classify_attempts == 1 for i in range(1, 11))


def test_save_result_ignores_missing_rows(db):
    assert save_result(db, 999, ArchivistResult(RepoStatus.COMPLETE, "r", classified_by="x:y")) is False


def test_tally_summary_mentions_failures():
    t = Tally(total=3)
    t.record(ArchivistResult(RepoStatus.COMPLETE, "r", classified_by="a:b", provider="a"))
    t.record(ArchivistResult(RepoStatus.UNKNOWN, "r", problem="bad"))
    text = "\n".join(t.summary())
    assert "Rows finished: 2 of 3" in text and "failed 1" in text and "a:b 1" in text


# -- dry run and set-up errors ---------------------------------------------------------------

def test_dry_run_sends_and_writes_nothing(db):
    add(db, id=1, full_name="o/tool")
    add(db, id=2, full_name="o/archived", archived=True)
    lines = []
    provider = Scripted({})
    report = dry_run(ClassifyOptions(providers="nosuchprovider"), db, out=lines.append,
                     archivist=Archivist(provider))
    text = "\n".join(lines)
    assert report["rows"] == 2 and report["llm_calls"] == 1 and report["heuristic"] == {"DEAD": 1}
    assert "Full prompt for o/tool:" in text and "Name: o/tool" in text
    assert "nosuchprovider" in text and "not usable" in text
    assert provider.calls == []
    assert get(db, 1).classify_attempts == 0 and get(db, 1).classified_by is None


async def test_no_usable_provider_exits_with_a_clear_message(db):
    add(db, id=1, full_name="o/tool")
    lines = []
    code = await _main(ClassifyOptions(providers="nosuchprovider"), db, lines.append)
    assert code == 2
    text = "\n".join(lines)
    assert "Cannot classify" in text and "ARCHIVIST_PROVIDERS" in text
    assert get(db, 1).classify_attempts == 0


async def test_empty_queue_needs_no_provider(db):
    lines = []
    assert await _main(ClassifyOptions(providers="nosuchprovider"), db, lines.append) == 0
    assert "Nothing to classify" in lines[0]
