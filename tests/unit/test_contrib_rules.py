"""The rules of contributing, without HTTP or a database."""
from datetime import datetime, timedelta

import pytest

from necromancer.contrib import rules
from necromancer.contrib.rules import RuleError, Standing, evaluate

NOW = datetime(2026, 12, 5, 12, 0)


@pytest.mark.parametrize("text,expected", [
    ("tiny/tool", ("tiny", "tool")),
    ("https://github.com/Tiny/tool.py", ("Tiny", "tool.py")),
    ("github.com/tiny/tool.git", ("tiny", "tool")),
    ("http://www.github.com/tiny/tool/tree/main/src", ("tiny", "tool")),
    ("https://github.com/tiny/tool?tab=readme", ("tiny", "tool")),
])
def test_parse_repo_ref(text, expected):
    assert rules.parse_repo_ref(text) == expected


@pytest.mark.parametrize("text,code", [
    ("", "bad_repo"), ("tiny", "bad_repo"), ("-x/y", "bad_repo"), ("a/b/c", "bad_repo"),
    ("https://gitlab.com/a/b", "not_github"), ("tiny/..", "bad_repo"), ("x" * 400, "bad_repo"),
])
def test_parse_repo_ref_refusals(text, code):
    with pytest.raises(RuleError) as exc:
        rules.parse_repo_ref(text)
    assert exc.value.code == code


def test_labels_never_unknown():
    assert rules.check_label("complete") == "COMPLETE"
    for bad in ("UNKNOWN", "", None, "alive"):
        with pytest.raises(RuleError):
            rules.check_label(bad)


def test_sides():
    assert rules.side("MAINTAINED") == rules.side("COMPLETE") == "keep"
    assert rules.side("ABANDONED") == rules.side("DEAD") == rules.side("GENERATED") == "bury"
    assert rules.side("UNKNOWN") is None and rules.side(None) is None


def test_notes_are_plain_words():
    assert rules.clean_note("  Works   fine,\n\tno issues ") == "Works fine, no issues"
    assert rules.clean_note("   ") is None and rules.clean_note(None) is None
    assert rules.clean_note("bell\x07 here") == "bell here"
    for bad in ("see https://spam.example", "go to www.spam", "<b>bold</b>", "buy at cheap-pills.com", "&amp;"):
        with pytest.raises(RuleError) as exc:
            rules.clean_note(bad)
        assert exc.value.code == "note_not_plain"
    with pytest.raises(RuleError) as exc:
        rules.clean_note("a" * (rules.MAX_NOTE + 1))
    assert exc.value.code == "note_too_long"


def test_refusal_reasons():
    base = {"stargazers_count": 10, "size": 5, "fork": False, "archived": False}
    assert rules.refusal_reason(base, 5000) is None
    assert rules.refusal_reason({**base, "stargazers_count": 5000}, 5000) is None
    assert rules.refusal_reason({**base, "stargazers_count": 5001}, 5000)[0] == "too_famous"
    assert "5,001 stars" in rules.refusal_reason({**base, "stargazers_count": 5001}, 5000)[1]
    assert rules.refusal_reason({**base, "fork": True}, 5000)[0] == "fork"
    assert rules.refusal_reason({**base, "archived": True, "size": 0}, 5000)[0] == "empty"
    assert rules.refusal_reason({**base, "size": 0}, 5000)[0] == "empty"
    assert rules.refusal_reason({**base, "archived": True}, 5000) is None  # archived with content is fine
    assert rules.refusal_reason({**base, "private": True}, 5000)[0] == "not_found"


def test_ownership_is_checked_case_blind():
    assert rules.owns_repo("Alice", "alice/tool")
    assert not rules.owns_repo("alice", "alicex/tool")
    assert not rules.owns_repo(None, "alice/tool")


def test_standing_and_looks_needed():
    fresh = Standing(decided=0, confirmed=0)
    assert fresh.rate is None and not fresh.low
    assert not Standing(decided=4, confirmed=0).low          # too few decided to judge
    assert Standing(decided=5, confirmed=2).low              # 40% upheld
    assert not Standing(decided=5, confirmed=3).low          # 60% is fine
    assert rules.looks_needed(own=False, standing=fresh) == 1
    assert rules.looks_needed(own=True, standing=fresh) == 2
    assert rules.looks_needed(own=True, standing=Standing(10, 1)) == 3


def test_account_checks():
    ok = dict(github_created_at=NOW - timedelta(days=30), is_banned=False, terms_ok=True, now=NOW, min_age_days=7)
    rules.check_account(**ok)
    for change, code in ((dict(is_banned=True), "banned"), (dict(terms_ok=False), "terms"),
                         (dict(github_created_at=NOW - timedelta(days=6)), "account_age"),
                         (dict(github_created_at=None), "account_age")):
        with pytest.raises(RuleError) as exc:
            rules.check_account(**{**ok, **change})
        assert exc.value.code == code
    rules.check_account(**{**ok, "github_created_at": NOW - timedelta(days=7)})


def test_daily_limit():
    kw = dict(now=NOW, limit=30, new_account_limit=10, new_account_days=30)
    fresh = Standing(0, 0)
    assert rules.daily_limit(github_created_at=NOW - timedelta(days=400), standing=fresh, **kw)[0] == 30
    assert rules.daily_limit(github_created_at=NOW - timedelta(days=10), standing=fresh, **kw)[0] == 10
    assert rules.daily_limit(github_created_at=NOW - timedelta(days=400), standing=Standing(6, 1), **kw)[0] == 10


def test_evaluate_every_branch():
    # Waiting, then agreed.
    assert evaluate(contributed_label="COMPLETE", review_labels=[], looks_needed=1).state == "pending"
    assert evaluate(contributed_label="COMPLETE", review_labels=["MAINTAINED"], looks_needed=1).state == "confirmed"
    # Own project: one agreeing look is not enough.
    assert evaluate(contributed_label="COMPLETE", review_labels=["COMPLETE"], looks_needed=2).state == "pending"
    assert evaluate(contributed_label="COMPLETE", review_labels=["COMPLETE"] * 2, looks_needed=2).state == "confirmed"
    # Any disagreement opens a dispute.
    assert evaluate(contributed_label="COMPLETE", review_labels=["DEAD"], looks_needed=1).state == "disputed"
    assert evaluate(contributed_label="COMPLETE", review_labels=["COMPLETE", "DEAD"], looks_needed=2).state == "disputed"
    # A dispute settles when one side leads by two (the contributor counts as one).
    assert evaluate(contributed_label="COMPLETE", review_labels=["DEAD", "COMPLETE"], looks_needed=1).state == "disputed"
    out = evaluate(contributed_label="COMPLETE", review_labels=["DEAD", "COMPLETE", "MAINTAINED"], looks_needed=1)
    assert out.state == "confirmed" and out.winning_side == "keep"
    out = evaluate(contributed_label="COMPLETE", review_labels=["DEAD", "ABANDONED"], looks_needed=1)
    assert out.state == "disputed"
    out = evaluate(contributed_label="COMPLETE", review_labels=["DEAD", "ABANDONED", "DEAD"], looks_needed=1)
    assert out.state == "rejected" and out.winning_side == "bury"
    # Leading by two is not enough if fewer looks agreed than needed.
    out = evaluate(contributed_label="DEAD", review_labels=["COMPLETE", "DEAD", "DEAD"], looks_needed=3)
    assert out.state == "disputed"


def test_day_boundaries():
    assert rules.day_start(NOW) == datetime(2026, 12, 5)
    assert rules.next_day(NOW) == datetime(2026, 12, 6)
