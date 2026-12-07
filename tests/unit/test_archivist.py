"""The Archivist: prompt v2, honest parsing, and recording who answered."""
import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

import necromancer.agents.archivist as archivist_mod
from necromancer.agents.archivist import (
    ARCHIVIST_PROMPT,
    NOT_FETCHED,
    PROMPT_VERSION,
    Archivist,
    ArchivistResult,
    get_archivist,
    parse_answer,
)
from necromancer.agents.providers import AllProvidersParked, Completion, LLMProvider, NoProviderAvailable
from necromancer.db.models import Repo, RepoStatus

NOW = datetime(2026, 12, 5, tzinfo=timezone.utc)


class FakeProvider(LLMProvider):
    """Answers with fixed text and remembers the prompts it got."""

    def __init__(self, text="", *, error=None, finish="stop", name="fake", model="m1"):
        self.text, self.error, self.finish = text, error, finish
        self.name, self.model = name, model
        self.prompts: list[str] = []

    async def complete(self, prompt):
        self.prompts.append(prompt)
        if self.error:
            raise self.error
        return Completion(text=self.text, provider=self.name, model=self.model, tokens=42,
                          finish_reason=self.finish)


def answer(**fields):
    base = {"verdict": "ELIGIBLE", "status": "COMPLETE", "confidence": 0.8, "reason": "Finished tool.",
            "summary": "Converts CSV to JSON.", "category": "data conversion", "audience": "developers"}
    base.update(fields)
    return json.dumps({k: v for k, v in base.items() if v is not None})


def bare_repo(**fields) -> Repo:
    base = dict(github_id=1, full_name="owner/bare", description=None, stars=3, readme=None,
                file_tree=None, size_kb=None, status=RepoStatus.UNKNOWN)
    base.update(fields)
    return Repo(**base)


# -- parsing ----------------------------------------------------------------------

@pytest.mark.parametrize("verdict,status,expected", [
    ("ELIGIBLE", "COMPLETE", RepoStatus.COMPLETE),
    ("ELIGIBLE", "MAINTAINED", RepoStatus.MAINTAINED),
    ("INELIGIBLE", "ABANDONED", RepoStatus.ABANDONED),
    ("INELIGIBLE", "DEAD", RepoStatus.DEAD),
    ("INELIGIBLE", "GENERATED", RepoStatus.GENERATED),
    ("eligible", " complete ", RepoStatus.COMPLETE),
])
def test_parse_consistent_answers(verdict, status, expected):
    got, problem, _ = parse_answer({"verdict": verdict, "status": status})
    assert (got, problem) == (expected, None)


@pytest.mark.parametrize("data,needle", [
    ({"verdict": "ELIGIBLE", "status": "DEAD"}, "contradictory answer: ELIGIBLE with DEAD"),
    ({"verdict": "INELIGIBLE", "status": "MAINTAINED"}, "contradictory"),
    ({"verdict": "ELIGIBLE", "status": "GENERATED"}, "contradictory"),
    ({"verdict": "ELIGIBLE", "status": "THRIVING"}, "unknown status 'THRIVING'"),
    ({"status": "COMPLETE"}, "no verdict"),
    ({"verdict": "ELIGIBLE"}, "no status"),
    ({"verdict": "MAYBE", "status": "COMPLETE"}, "unknown verdict"),
    ({"verdict": "ELIGIBLE", "status": "UNKNOWN"}, "model answered UNKNOWN"),
    ({}, "no status"),
])
def test_parse_untrustworthy_answers_become_unknown(data, needle):
    got, problem, _ = parse_answer(data)
    assert got == RepoStatus.UNKNOWN
    assert needle in problem


def test_parse_v1_shapes_still_read():
    assert parse_answer({"eligibility": "ELIGIBLE", "sub_status": "MAINTAINED"})[0] == RepoStatus.MAINTAINED
    assert parse_answer({"status": "INELIGIBLE", "sub_status": "DEAD"})[0] == RepoStatus.DEAD


def test_parse_extra_fields_and_confidence_forms():
    _, _, f = parse_answer({"verdict": "ELIGIBLE", "status": "COMPLETE", "confidence": "85%",
                            "summary": "  Does   a thing.\n", "category": "x" * 300, "audience": ["not", "text"]})
    assert f["confidence"] == 0.85
    assert f["summary"] == "Does a thing."
    assert len(f["category"]) == 120
    assert f["audience"] is None
    assert parse_answer({"confidence": "high"})[2]["confidence"] == 0.9
    assert parse_answer({"confidence": 7})[2]["confidence"] == 0.07
    assert parse_answer({"confidence": -1})[2]["confidence"] is None
    assert parse_answer({"confidence": "sure"})[2]["confidence"] is None


def test_parse_result_records_the_problem_in_the_reason():
    r = Archivist(FakeProvider())._parse_result({"verdict": "ELIGIBLE", "status": "DEAD", "reason": "Old."})
    assert r.status == RepoStatus.UNKNOWN
    assert r.problem.startswith("contradictory")
    assert "Old." in r.reason
    assert not r.ok


# -- the prompt ------------------------------------------------------------------------

def test_prompt_marks_missing_evidence_not_fetched_never_zero():
    prompt = Archivist(FakeProvider())._format_prompt(bare_repo(pushed_at=None, created_at=None), now=NOW)
    assert "Last push: not fetched" in prompt
    assert "0 days ago" not in prompt
    assert "Commits: not fetched" in prompt
    assert "Issues: not fetched" in prompt
    assert "Pull requests: not fetched" in prompt
    assert "Releases: not fetched" in prompt
    assert "Forks: not fetched" in prompt
    assert "Size: not fetched KB" in prompt
    assert "Top-level files: not fetched" in prompt
    assert "Is a fork: not fetched" in prompt
    assert "Recent issues:\n  not fetched" in prompt
    assert "Description: (no description)" in prompt
    assert "(no README found, or not fetched)" in prompt


def test_prompt_shows_real_zeros_as_zeros():
    repo = bare_repo(open_issues=0, closed_issues=0, open_prs=0, merged_prs=None, releases_count=0,
                     commits_last_year=0, total_commits=250, forks=0)
    prompt = Archivist(FakeProvider())._format_prompt(repo, now=NOW)
    assert "Commits: 0 in the last year; 250 in total" in prompt
    assert "Issues: 0 open; 0 closed" in prompt
    assert "Pull requests: 0 open; not fetched merged" in prompt
    assert "Releases: none" in prompt
    assert "Forks: 0" in prompt


def test_prompt_carries_all_the_evidence():
    repo = bare_repo(
        full_name="owner/tool", description="Converts CSV to JSON", language="Go", stars=42, size_kb=2048,
        license="MIT", topics='["cli", "csv"]', homepage="https://tool.example", is_fork=False,
        created_at=datetime(2020, 1, 1), pushed_at=datetime(2026, 11, 25),
        releases_count=7, last_release_at=datetime(2025, 12, 5),
        recent_issues=json.dumps([{"title": "Crash on empty file", "state": "OPEN", "created_at": "2026-10-01T00:00:00Z"},
                                  {"title": "Add TSV", "state": "CLOSED"}]),
        file_tree="cmd/, main.go, go.mod",
        deps=json.dumps({"go.mod": {"dependencies": {"github.com/spf13/cobra": "v1.8.0"}}}),
        readme="# Tool\n\nConverts CSV.", readme_path="README.rst",
    )
    prompt = Archivist(FakeProvider())._format_prompt(repo, now=NOW)
    assert "Name: owner/tool" in prompt
    assert "Homepage: https://tool.example" in prompt
    assert "Language: Go; Stars: 42; Forks: not fetched; Size: 2048 KB; License: MIT" in prompt
    assert "Last push: 2026-11-25 (10 days ago)" in prompt
    assert "Created: 2020-01-01" in prompt
    assert "Topics: cli, csv" in prompt
    assert "Releases: 7; last release 2025-12-05 (365 days ago)" in prompt
    assert "  - [open, 2026-10-01] Crash on empty file" in prompt
    assert "  - [closed] Add TSV" in prompt
    assert "Top-level files: cmd/, main.go, go.mod" in prompt
    assert "Dependencies: go.mod: github.com/spf13/cobra" in prompt
    assert "README (README.rst) (" in prompt
    assert "<<<README\n# Tool" in prompt


def test_prompt_rules_and_answer_shape():
    prompt = Archivist(FakeProvider())._format_prompt(bare_repo(), now=NOW)
    assert "Age is evidence, never a verdict" in prompt
    for key in ('"what"', '"kind"', '"verdict"', '"status"', '"confidence"', '"reason"', '"summary"', '"category"', '"audience"'):
        assert key in prompt
    assert "MAINTAINED|COMPLETE|ABANDONED|DEAD|GENERATED" in prompt
    assert PROMPT_VERSION == "v3"
    assert "README>>>" in ARCHIVIST_PROMPT


def test_prompt_asks_what_it_is_before_whether_it_is_alive():
    # v2 judged bot-refreshed lists "maintained" because they had been pushed recently.
    assert ARCHIVIST_PROMPT.index("Step 1. What is in the repository?") < ARCHIVIST_PROMPT.index("MAINTAINED  ELIGIBLE")
    assert "Never give a recent push as the reason for MAINTAINED" in ARCHIVIST_PROMPT
    # The model says what the repo is and why before it commits to a status.
    shape = ARCHIVIST_PROMPT[ARCHIVIST_PROMPT.index('{{"what"'):]
    assert (shape.index('"what"') < shape.index('"kind"') < shape.index('"reason"') < shape.index('"status"')
            < shape.index('"verdict"'))
    assert "Only a project can be ELIGIBLE" in ARCHIVIST_PROMPT


def test_prompt_statuses_match_the_five_the_benchmark_is_labelled_with():
    for status in ("MAINTAINED  ELIGIBLE", "COMPLETE    ELIGIBLE", "ABANDONED   INELIGIBLE", "DEAD        INELIGIBLE",
                   "GENERATED   INELIGIBLE"):
        assert status in ARCHIVIST_PROMPT


def test_prompt_has_no_long_dashes():
    assert not any(ch in ARCHIVIST_PROMPT for ch in "\u2012\u2013\u2014\u2015")


def test_prompt_passes_on_what_the_keyword_rules_found():
    feed = bare_repo(full_name="a/v2ray-configs", description="Free V2ray Configs, Updating Every 15 minutes.")
    prompt = Archivist(FakeProvider())._format_prompt(feed, now=NOW)
    assert "Automatic check: this looks like a list that a script refreshes on a schedule, not software" in prompt
    assert "Updating Every" in prompt
    tool = bare_repo(full_name="a/tool", description="Converts CSV to JSON", topics='["cli"]', readme="# Tool")
    assert "Automatic check: nothing unusual found" in Archivist(FakeProvider())._format_prompt(tool, now=NOW)
    assert "sometimes wrong" in ARCHIVIST_PROMPT


@pytest.mark.parametrize("kind", ["script_output", "catalogue", "personal_or_site", "nothing", "Script Output",
                                  "PERSONAL-OR-SITE"])
def test_parse_a_kind_that_is_not_a_project_cannot_be_eligible(kind):
    got, problem, _ = parse_answer({"kind": kind, "status": "MAINTAINED", "verdict": "ELIGIBLE"})
    assert got == RepoStatus.UNKNOWN
    assert problem.startswith("contradictory answer: kind ")
    assert "MAINTAINED" in problem


@pytest.mark.parametrize("data, expected", [
    ({"kind": "project", "status": "MAINTAINED", "verdict": "ELIGIBLE"}, RepoStatus.MAINTAINED),
    ({"kind": "project", "status": "DEAD", "verdict": "INELIGIBLE"}, RepoStatus.DEAD),
    ({"kind": "script_output", "status": "GENERATED", "verdict": "INELIGIBLE"}, RepoStatus.GENERATED),
    ({"kind": "nothing", "status": "DEAD", "verdict": "INELIGIBLE"}, RepoStatus.DEAD),
    # A kind the prompt never offered is not held against the answer, and neither is a missing one.
    ({"kind": "library", "status": "COMPLETE", "verdict": "ELIGIBLE"}, RepoStatus.COMPLETE),
    ({"kind": None, "status": "COMPLETE", "verdict": "ELIGIBLE"}, RepoStatus.COMPLETE),
    ({"status": "COMPLETE", "verdict": "ELIGIBLE"}, RepoStatus.COMPLETE),
])
def test_parse_kind_agrees_or_is_absent(data, expected):
    assert parse_answer(data)[:2] == (expected, None)


def test_parse_ignores_the_working_out_key():
    got, problem, fields = parse_answer({"what": "a list of proxies", "reason": "Refreshed hourly by a script.",
                                         "status": "GENERATED", "verdict": "INELIGIBLE"})
    assert (got, problem) == (RepoStatus.GENERATED, None)
    assert "what" not in fields


def test_prompt_truncates_long_readme_and_flags_link_dumps():
    a = Archivist(FakeProvider(), readme_chars=500)
    prompt = a._format_prompt(bare_repo(readme="x" * 8000), now=NOW)
    assert "8000 chars total, first 500 shown" in prompt
    assert "x" * 500 + "..." in prompt
    dump = "\n".join(f"- [p{i}](https://example.com/{i})" for i in range(60))
    assert "README link-ratio: 100% of lines" in a._format_prompt(bare_repo(readme=dump), now=NOW)


def test_prompt_recent_issues_shapes():
    a = Archivist(FakeProvider())
    by_state = a._format_prompt(bare_repo(recent_issues=json.dumps({"open": [{"title": "Bug"}], "closed": []})), now=NOW)
    assert "  - [open] Bug" in by_state
    assert "Recent issues:\n  none" in a._format_prompt(bare_repo(recent_issues="[]"), now=NOW)
    assert "  - plain title" in a._format_prompt(bare_repo(recent_issues='["plain title"]'), now=NOW)


def test_prompt_dependency_summary_is_compact():
    deps = {"package.json": {"name": "x", "dependencies": {f"pkg{i}": "1" for i in range(40)}, "scripts": {}}}
    prompt = Archivist(FakeProvider())._format_prompt(bare_repo(deps=json.dumps(deps)), now=NOW)
    assert "package.json: pkg0, pkg1" in prompt and "(+15 more)" in prompt
    assert "Dependencies: none found (or not fetched)" in Archivist(FakeProvider())._format_prompt(bare_repo(), now=NOW)


# -- classify ---------------------------------------------------------------------------

async def test_classify_records_provider_model_and_extras(healthy_repo):
    provider = FakeProvider(answer())
    result = await Archivist(provider).classify(healthy_repo)
    assert result.status == RepoStatus.COMPLETE and result.ok
    assert (result.classified_by, result.provider, result.model) == ("fake:m1", "fake", "m1")
    assert result.prompt_version == PROMPT_VERSION
    assert (result.summary, result.category, result.audience) == (
        "Converts CSV to JSON.", "data conversion", "developers")
    assert result.confidence == 0.8 and result.tokens == 42
    assert len(provider.prompts) == 1


async def test_classify_contradiction_is_unknown_but_says_who(healthy_repo):
    result = await Archivist(FakeProvider(answer(status="DEAD"))).classify(healthy_repo)
    assert result.status == RepoStatus.UNKNOWN
    assert "contradictory" in result.problem
    assert result.classified_by == "fake:m1"
    assert not result.ok


FEED = dict(full_name="a/v2ray-configs", description="Free V2ray Configs, Updating Every 15 minutes.",
            readme="# configs", stars=40, license="MIT")


async def test_classify_holds_a_repo_the_model_likes_and_the_rules_do_not():
    result = await Archivist(FakeProvider(answer(status="MAINTAINED"))).classify(bare_repo(**FEED))
    assert result.status == RepoStatus.UNKNOWN and not result.ok
    assert result.problem.startswith("held for a person: the model says MAINTAINED")
    assert "a list that a script refreshes on a schedule" in result.problem
    assert result.classified_by == "fake:m1"          # who said it is still on record
    assert "Model said:" in result.reason


async def test_classify_lets_the_model_reject_what_the_rules_flag():
    result = await Archivist(FakeProvider(answer(verdict="INELIGIBLE", status="GENERATED"))).classify(bare_repo(**FEED))
    assert result.status == RepoStatus.GENERATED and result.ok and result.problem is None


async def test_classify_does_not_hold_an_ordinary_project(healthy_repo):
    result = await Archivist(FakeProvider(answer(status="MAINTAINED"))).classify(healthy_repo)
    assert result.status == RepoStatus.MAINTAINED and result.ok


async def test_classify_unparseable_answer(healthy_repo):
    result = await Archivist(FakeProvider("I think it is fine.")).classify(healthy_repo)
    assert result.status == RepoStatus.UNKNOWN
    assert result.problem.startswith("unparseable answer")
    cut = await Archivist(FakeProvider('{"verdict": "ELIG', finish="length")).classify(healthy_repo)
    assert "cut off at max_tokens" in cut.problem


async def test_classify_llm_error_is_unknown(healthy_repo):
    result = await Archivist(FakeProvider(error=NoProviderAvailable("all failed"))).classify(healthy_repo)
    assert result.status == RepoStatus.UNKNOWN
    assert "LLM classification failed" in result.reason
    assert not result.deferred


async def test_classify_all_parked_is_deferred(healthy_repo):
    result = await Archivist(FakeProvider(error=AllProvidersParked("parked", 900))).classify(healthy_repo)
    assert result.deferred and result.status == RepoStatus.UNKNOWN


async def test_classify_heuristic_skips_the_call(archived_repo):
    provider = FakeProvider(answer())
    result = await Archivist(provider).classify(archived_repo)
    assert result.status == RepoStatus.DEAD
    assert result.classified_by == "heuristic" and result.source == "heuristic"
    assert result.confidence == 1.0
    assert provider.prompts == []


async def test_classify_link_dump_skips_the_call(tmp_db):
    repo = Repo(github_id=99998, full_name="test/star-list", stars=43, license="MIT", deps='{"p": "1"}',
                readme="\n".join(f"- [proj{i}](https://github.com/u/{i})" for i in range(60)),
                size_kb=100, status=RepoStatus.UNKNOWN)
    provider = FakeProvider(answer())
    result = await Archivist(provider).classify(repo)
    assert result.status == RepoStatus.GENERATED
    assert "link-ratio 100%" in result.reason
    assert provider.prompts == []


async def test_classify_still_accepts_old_dict_providers(healthy_repo):
    old = MagicMock()
    old.classify = AsyncMock(return_value={"eligibility": "ELIGIBLE", "sub_status": "MAINTAINED", "reason": "Active"})
    result = await Archivist(old).classify(healthy_repo)
    assert result.status == RepoStatus.MAINTAINED
    old.classify.assert_called_once()


async def test_get_archivist_builds_from_the_chain(monkeypatch):
    seen = {}

    def fake_build_chain(spec, model):
        seen["args"] = (spec, model)
        return FakeProvider()

    monkeypatch.setattr(archivist_mod, "build_chain", fake_build_chain)
    a = await get_archivist("groq", "some/model")
    assert isinstance(a, Archivist)
    assert seen["args"] == ("groq", "some/model")


def test_result_ok_rules():
    assert ArchivistResult(RepoStatus.COMPLETE, "r").ok
    assert not ArchivistResult(RepoStatus.UNKNOWN, "r").ok
    assert not ArchivistResult(RepoStatus.COMPLETE, "r", problem="x").ok
    assert not ArchivistResult(RepoStatus.COMPLETE, "r", deferred=True).ok
    assert NOT_FETCHED == "not fetched"
