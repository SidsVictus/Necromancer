"""Decision 26: a repo with too little written down to judge is hidden, not sent to a model, not held for a person,
and read again once a fetch finds more written."""
import json

from necromancer.agents.archivist import KIND_RULE, Archivist, nothing_to_read_result
from necromancer.agents.providers import Completion, LLMProvider
from necromancer.commands.classify import Tally, save_result
from necromancer.commands.corpus import find_unjudged_thin
from necromancer.db.models import Repo, RepoStatus
from necromancer.export import shape
from necromancer.github.store import apply_fetched, requeue_if_now_readable

ANSWER = json.dumps({"verdict": "ELIGIBLE", "status": "COMPLETE", "confidence": 0.8, "reason": "Finished."})


class FakeProvider(LLMProvider):
    def __init__(self):
        self.name, self.model, self.prompts = "fake", "m1", []

    async def complete(self, prompt):
        self.prompts.append(prompt)
        return Completion(text=ANSWER, provider=self.name, model=self.model, tokens=10, finish_reason="stop")


def thin_repo(i=1, **kw) -> Repo:
    base = dict(github_id=i, full_name=f"someone/homework{i}", description=None, topics=None, stars=0,
                readme="# homework\nmy first repo", file_tree="main.py", size_kb=4, status=RepoStatus.UNKNOWN)
    base.update(kw)
    return Repo(**base)


# -- the rule ---------------------------------------------------------------------

async def test_thin_repo_is_settled_without_asking_the_model():
    provider = FakeProvider()
    result = await Archivist(provider).classify(thin_repo())
    assert provider.prompts == []
    assert result.status == RepoStatus.NOTHING_TO_READ and result.ok
    assert result.classified_by == KIND_RULE and result.source == "rule"
    assert "Too little written down to judge" in result.reason and "README of 24 characters" in result.reason


async def test_a_readme_never_stored_still_goes_to_the_model_and_is_held_as_before():
    # None means "not fetched": the fetcher misses README.rst and docs/README. The model is asked, and
    # its "eligible" answer meets the hold of decision 22, exactly as before decision 26.
    provider = FakeProvider()
    result = await Archivist(provider).classify(thin_repo(readme=None))
    assert len(provider.prompts) == 1
    assert result.status == RepoStatus.UNKNOWN and result.problem.startswith("held for a person")


async def test_a_short_readme_with_a_real_description_goes_to_the_model():
    provider = FakeProvider()
    result = await Archivist(provider).classify(thin_repo(description="Converts CSV files to clean JSON tables"))
    assert len(provider.prompts) == 1 and result.status == RepoStatus.COMPLETE


async def test_topics_alone_are_enough_to_ask_the_model():
    provider = FakeProvider()
    await Archivist(provider).classify(thin_repo(topics=json.dumps(["csv", "json"])))
    assert len(provider.prompts) == 1


def test_another_kind_rule_wins_over_nothing_to_read():
    # Dotfiles or a site's source go to the model and the hold as before, not hidden as unreadable.
    assert nothing_to_read_result(thin_repo(full_name="someone/dotfiles", readme="# dotfiles\nmy dotfiles")) is None
    assert nothing_to_read_result(thin_repo(full_name="someone/someone.github.io", readme="# my site")) is None


# -- storing it -------------------------------------------------------------------

def test_saved_row_is_judged_hidden_and_out_of_the_queue(tmp_db):
    repo = thin_repo()
    tmp_db.add(repo)
    tmp_db.commit()
    rid, result = repo.id, nothing_to_read_result(repo)
    assert save_result(lambda: tmp_db, rid, result) is True
    row = tmp_db.get(Repo, rid)
    assert row.status == RepoStatus.NOTHING_TO_READ.value and row.classified_by == KIND_RULE
    assert row.prompt_version is None and row.analyzed_at is not None


def test_tally_counts_it_on_its_own():
    t = Tally(total=1)
    t.record(nothing_to_read_result(thin_repo()))
    assert t.eligible == 0 and t.ineligible == 0 and t.failed == 0
    assert "N1 |" in t.line()
    assert "too little to judge 1" in t.summary()[2]


# -- reading it again ---------------------------------------------------------------

def settled(**kw) -> Repo:
    repo = thin_repo(**kw)
    r = nothing_to_read_result(repo)
    repo.status, repo.classified_by, repo.reason, repo.classify_attempts = r.status.value, r.classified_by, r.reason, 1
    return repo


def test_a_fetch_that_finds_a_real_readme_puts_it_back_in_the_queue():
    repo = settled()
    apply_fetched(repo, {"readme": "# Tidy\n\n" + "Tidy reads messy CSV files and writes clean tables. " * 5,
                         "readme_path": "README.md"})
    assert repo.status == RepoStatus.UNKNOWN.value
    assert repo.classified_by is None and repo.reason is None and repo.classify_attempts == 0


def test_a_fetch_that_finds_a_description_puts_it_back_too():
    repo = settled()
    apply_fetched(repo, {"description": "A small tool that renames photos by the date they were taken"})
    assert repo.status == RepoStatus.UNKNOWN.value


def test_a_fetch_that_finds_nothing_new_leaves_it_alone():
    repo = settled()
    apply_fetched(repo, {"stars": 2})
    assert repo.status == RepoStatus.NOTHING_TO_READ.value and repo.classified_by == KIND_RULE


def test_other_verdicts_are_never_requeued():
    repo = thin_repo(status=RepoStatus.DEAD.value, classified_by="fake:m1", readme="# Tidy\n\n" + "words " * 50)
    assert requeue_if_now_readable(repo) is False and repo.status == RepoStatus.DEAD.value


# -- settling rows that were held before decision 26 ----------------------------------

def test_settle_thin_finds_only_unjudged_non_benchmark_rows_with_a_stored_readme(tmp_db):
    held = thin_repo(1, classify_attempts=1, last_error="nim:bolt: held for a person: ...")
    fresh = thin_repo(2)
    bench = thin_repo(3, source="benchmark")
    judged = thin_repo(4, status=RepoStatus.DEAD.value, classified_by="nim:bolt")
    no_readme = thin_repo(5, readme=None)
    real = thin_repo(6, description="Converts CSV files to clean JSON tables")
    tmp_db.add_all([held, fresh, bench, judged, no_readme, real])
    tmp_db.commit()
    names = {r.full_name for r, _ in find_unjudged_thin(tmp_db)}
    assert names == {"someone/homework1", "someone/homework2"}


# -- the ledger -----------------------------------------------------------------------

def test_ledger_names_it_and_does_not_count_it_as_waiting(tmp_db):
    tmp_db.add_all([settled(i=1), settled(i=2), thin_repo(3, full_name="o/new")])
    tmp_db.commit()
    s = shape.get_stats(session=tmp_db)
    v = {x["id"]: x for x in s["byVerdict"]}
    assert v["unreadable"] == {"id": "unreadable", "name": "Too little to judge", "count": 2, "eligible": False}
    assert s["awaiting"] == 1 and s["judged"] == 2 and s["eligible"] == 0
