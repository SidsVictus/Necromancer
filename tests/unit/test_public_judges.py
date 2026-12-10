"""Verdicts from NVIDIA's hosted trial endpoints, and the legacy ones of unknown provider, may not be shown:
the site treats those repos as not judged."""
from necromancer.config import settings
from necromancer.db.models import Repo, RepoStatus
from necromancer.export import shape


def repo(i: int, status: str, by: str | None) -> Repo:
    return Repo(github_id=i, full_name=f"o/r{i}", stars=50, status=status, classified_by=by, readme="# r\n" + "x " * 80)


def seed(db):
    db.add_all([
        repo(1, RepoStatus.MAINTAINED.value, "legacy"),
        repo(2, RepoStatus.COMPLETE.value, "local:nemotron-3.5-bolt"),
        repo(3, RepoStatus.MAINTAINED.value, "nim:nvidia/nemotron-3.5-bolt-e4b"),
        repo(4, RepoStatus.DEAD.value, "nim:nvidia/nemotron-3.5-bolt-e4b"),
        repo(5, RepoStatus.UNKNOWN.value, None),
        repo(6, RepoStatus.COMPLETE.value, None),
    ])
    db.commit()


def eligible_names(db) -> set[str]:
    return {r.full_name for r in db.query(Repo).filter(*shape.eligible_filter())}


def test_hosted_and_legacy_verdicts_never_reach_the_pool(tmp_db):
    seed(tmp_db)
    assert eligible_names(tmp_db) == {"o/r2", "o/r6"}


def test_ledger_counts_hosted_verdicts_as_not_judged(tmp_db):
    seed(tmp_db)
    s = shape.get_stats(session=tmp_db)
    assert s["exhumed"] == 6 and s["awaiting"] == 4 and s["judged"] == 2 and s["eligible"] == 2
    v = {x["id"]: x["count"] for x in s["byVerdict"]}
    assert sum(v.values()) == 6


def test_blank_setting_shows_every_verdict(tmp_db, monkeypatch):
    seed(tmp_db)
    monkeypatch.setattr(settings, "public_hidden_judges", "")
    assert eligible_names(tmp_db) == {"o/r1", "o/r2", "o/r3", "o/r6"}
    assert shape.get_stats(session=tmp_db)["awaiting"] == 1
