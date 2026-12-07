"""Craft score: no stars, and a missing signal is neutral, never a penalty."""
import json
from types import SimpleNamespace

from necromancer.ranking.craft import WEIGHTS, craft_parts, craft_score, parse_file_tree, score_repo

GOOD_README = (
    "# Widget\n\n"
    "![build](https://img.shields.io/badge/build-passing-green.svg)\n\n"
    + "Widget turns messy spreadsheets into tidy tables that other programs can read without fuss. " * 30
    + "\n\n## Installation\n\n```bash\npip install widget\n```\n\n## Usage\n\nRun it on a folder and it does the rest.\n"
)


def repo(**kw):
    base = dict(
        readme=GOOD_README, license="MIT", description="Turns messy spreadsheets into tidy tables",
        topics='["csv", "tables", "data"]', file_tree=None, deps=None, releases_count=None,
        open_issues=None, closed_issues=None, open_prs=None, merged_prs=None, homepage=None,
        stars=10, forks=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_missing_evidence_is_left_out_not_zero():
    known_only = craft_score(craft_parts(repo()))[0]
    # Every evidence column empty: the score is the mean of what we could see.
    assert known_only is not None and known_only > 0.9
    parts = craft_parts(repo())
    for k in ("tests", "ci", "releases", "issues", "docs", "examples"):
        assert parts[k]["score"] is None


def test_missing_scores_higher_than_known_bad():
    unknown = craft_score(craft_parts(repo(releases_count=None)))[0]
    zero = craft_score(craft_parts(repo(releases_count=0)))[0]
    assert unknown > zero


def test_known_good_evidence_keeps_score_and_raises_coverage():
    s1, c1 = craft_score(craft_parts(repo()))
    s2, c2 = craft_score(craft_parts(repo(
        releases_count=5, closed_issues=40, open_issues=2,
        file_tree='["tests/", "docs/", "examples/", ".github/", "pyproject.toml", "README.md"]',
    )))
    assert c2 > c1
    assert s2 >= s1 - 0.02


def test_stars_and_forks_do_not_count():
    a = score_repo(repo(stars=5))[0]
    b = score_repo(repo(stars=50_000, forks=9_000))[0]
    assert a == b


def test_parts_are_stored_with_reasons_and_coverage():
    score, raw = score_repo(repo(releases_count=2))
    doc = json.loads(raw)
    assert doc["score"] == score
    assert 0 < doc["coverage"] < 1
    assert set(doc["parts"]) == set(WEIGHTS)
    assert doc["parts"]["releases"] == {"score": 0.6, "weight": WEIGHTS["releases"], "why": "2 releases"}
    assert doc["parts"]["tests"]["score"] is None


def test_nothing_observable_gives_no_score():
    r = repo(readme=None, license=None, description=None, topics=None)
    parts = craft_parts(r)
    parts = {k: v for k, v in parts.items() if v["score"] is None}  # drop the known-zero ones
    assert craft_score(parts) == (None, 0.0)


def test_poor_repo_scores_low():
    r = repo(readme="# x", license=None, description="", topics="[]", file_tree="src/, main.py", deps="{}")
    score = score_repo(r)[0]
    assert score < 0.2


def test_file_tree_text_and_json():
    names, cut = parse_file_tree(".github/, tests/, README.md, setup.py (+12 more)")
    assert names == [".github", "tests", "README.md", "setup.py"] and cut
    names, cut = parse_file_tree('[{"name": "docs", "type": "tree"}, "src/"]')
    assert names == ["docs", "src"] and not cut
    assert parse_file_tree(None) == (None, False)


def test_tests_found_in_tree_deps_or_unknown_when_cut_short():
    assert craft_parts(repo(file_tree="tests/, setup.py"))["tests"]["score"] == 1.0
    assert craft_parts(repo(file_tree="src/, setup.py"))["tests"]["score"] == 0.0
    assert craft_parts(repo(file_tree="src/, setup.py (+40 more)"))["tests"]["score"] is None
    deps = '{"package.json": {"devDependencies": {"jest": "^29"}}}'
    assert craft_parts(repo(deps=deps))["tests"]["score"] == 1.0
    assert craft_parts(repo(deps=deps))["manifest"]["score"] == 1.0
