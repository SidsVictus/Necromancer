"""Craft score: how well made a repo looks, from 0 to 1, with no stars in it.

How it works, in three sentences. Each signal we can see (a real README, a
licence, tests, CI, a manifest, releases, issue handling, a description,
topics, docs, examples) gets a part score from 0 to 1 and a fixed weight. The
craft score is the weighted average of only the signals we could observe, so a
signal nobody has fetched yet is left out instead of counting as zero. The
parts, their weights, the reason for each and the share of the total weight
that was observable (``coverage``) are stored in ``quality_parts`` so anyone
can see why a repo scored what it did.

Stars, forks and watchers are never read here (owner's rule).
"""
import json
import re

from necromancer.export.text import readme_facts

VERSION = 1

#: Signal weights. A fully observed repo has all of them; most have half today.
WEIGHTS = {
    "readme": 3.0,
    "tests": 2.0,
    "ci": 1.5,
    "releases": 1.5,
    "issues": 1.5,
    "license": 1.0,
    "manifest": 1.0,
    "docs": 1.0,
    "examples": 0.5,
    "description": 0.5,
    "topics": 0.5,
}

_TEST_DIRS = {"test", "tests", "spec", "specs", "__tests__", "testing", "testdata", "e2e", "t", "test_data", "integration_tests"}
_TEST_FILES = re.compile(
    r"^(pytest\.ini|tox\.ini|noxfile\.py|conftest\.py|jest\.config\.\w+|vitest\.config\.\w+|karma\.conf\.\w+|"
    r"\.mocharc(\.\w+)?|phpunit\.xml(\.dist)?|codecov\.ya?ml|\.coveragerc|.*_test\.go|test_.*\.py|.*_test\.py|.*\.test\.[jt]sx?|.*\.spec\.[jt]sx?)$",
    re.I,
)
_TEST_DEPS = {"pytest", "jest", "vitest", "mocha", "ava", "tap", "jasmine", "karma", "nose", "hypothesis", "tox", "nox",
              "@jest/globals", "ts-jest", "uvu", "playwright", "@playwright/test", "cypress", "chai", "proptest",
              "quickcheck", "criterion", "rstest", "insta", "testify", "gomega", "ginkgo"}
_CI_ENTRIES = re.compile(
    r"^(\.github|\.travis\.ya?ml|\.gitlab-ci\.ya?ml|\.circleci|azure-pipelines\.ya?ml|jenkinsfile|appveyor\.ya?ml|"
    r"\.drone\.ya?ml|\.woodpecker(\.ya?ml)?|bitbucket-pipelines\.yml|\.buildkite|cirrus\.ya?ml|\.cirrus\.ya?ml)$",
    re.I,
)
_MANIFESTS = re.compile(
    r"^(package\.json|pyproject\.toml|setup\.py|setup\.cfg|requirements(\.txt|-\w+\.txt)?|pipfile|cargo\.toml|go\.mod|"
    r"pom\.xml|build\.gradle(\.kts)?|gemfile|composer\.json|deno\.json|environment\.ya?ml|.*\.gemspec|.*\.cabal|mix\.exs)$",
    re.I,
)
_DOCS = re.compile(r"^(docs?|documentation|book|site|website|wiki|man|mkdocs\.ya?ml|\.readthedocs\.ya?ml|docusaurus\.config\.\w+|book\.toml)$", re.I)
_EXAMPLES = re.compile(r"^(examples?|samples?|demos?|showcase|tutorials?|cookbook|playground)$", re.I)


def _loads(value):
    if value is None or value == "":
        return None
    if isinstance(value, (list, dict)):
        return value
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        return None


def parse_file_tree(raw: str | None) -> tuple[list[str] | None, bool]:
    """Top-level entry names from the stored file tree, and whether the list was cut short.

    Accepts a JSON list (of names or of {"name"/"path": ...} objects) or the
    older "a/, b, c (+72 more)" text. Returns (None, False) when not fetched.
    """
    if raw is None or not str(raw).strip():
        return None, False
    raw = str(raw).strip()
    truncated = False
    names: list[str] = []
    data = _loads(raw) if raw[:1] in "[{" else None
    if isinstance(data, dict):
        data = data.get("entries") or data.get("tree") or list(data.keys())
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                item = item.get("name") or item.get("path") or ""
            if item:
                names.append(str(item))
    else:
        m = re.search(r"\s*\(\+\d+ more\)\s*$", raw)
        if m:
            truncated = True
            raw = raw[: m.start()]
        names = [n.strip() for n in raw.split(",") if n.strip()]
    clean = [n.strip().rstrip("/").split("/")[-1] for n in names]
    return [n for n in clean if n], truncated


def parse_deps(raw: str | None) -> dict | None:
    """{manifest file: {"dependencies": {...}, ...}} or None when not fetched."""
    data = _loads(raw)
    return data if isinstance(data, dict) else None


def _part(score, why):
    return {"score": None if score is None else round(max(0.0, min(1.0, score)), 3), "why": why}


def _readme_part(readme):
    if readme is None:
        return _part(None, "README not fetched")
    facts = readme_facts(readme)
    words = facts["words"]
    if words == 0:
        return _part(0.0, "README has no prose")
    length = min(1.0, words / 400)
    structure = min(1.0, facts["headings"] / 3)
    usage = 1.0 if (facts["has_usage"] or facts["code_blocks"]) else 0.0
    score = 0.6 * length + 0.2 * structure + 0.2 * usage
    bits = [f"{words} words of prose", f"{facts['headings']} headings"]
    if usage:
        bits.append("usage or code examples")
    return _part(score, ", ".join(bits))


def _tree_has(names, pattern=None, exact=None):
    for n in names:
        if exact and n.lower() in exact:
            return n
        if pattern and pattern.match(n):
            return n
    return None


def _all_dep_names(deps):
    out = set()
    for body in (deps or {}).values():
        if not isinstance(body, dict):
            continue
        for key in ("dependencies", "devDependencies", "dev_dependencies", "dev-dependencies", "optional", "test"):
            section = body.get(key)
            if isinstance(section, dict):
                out.update(k.lower() for k in section)
            elif isinstance(section, list):
                out.update(str(k).lower().split(" ")[0] for k in section)
    return out


def craft_parts(repo) -> dict:
    """Every signal's part score and reason. A score of None means not observable yet."""
    names, truncated = parse_file_tree(getattr(repo, "file_tree", None))
    deps = parse_deps(getattr(repo, "deps", None))
    parts = {"readme": _readme_part(repo.readme)}

    # Tests: a test folder or file at the top level, or a test framework in the deps.
    hit = _tree_has(names or [], _TEST_FILES, _TEST_DIRS)
    dep_hit = sorted(_all_dep_names(deps) & _TEST_DEPS)
    if hit:
        parts["tests"] = _part(1.0, f"'{hit}' in the file tree")
    elif dep_hit:
        parts["tests"] = _part(1.0, f"test framework in the dependencies ({dep_hit[0]})")
    elif names is not None and not truncated:
        parts["tests"] = _part(0.0, "no tests visible in the file tree")
    else:
        # A cut-short tree can hide test files (Go keeps them beside the code).
        parts["tests"] = _part(None, "file tree not fetched" if names is None else "file tree cut short, tests not seen")

    if names is None:
        parts["ci"] = _part(None, "file tree not fetched")
    else:
        hit = _tree_has(names, _CI_ENTRIES)
        parts["ci"] = _part(1.0, f"'{hit}' in the file tree") if hit else _part(0.0, "no CI config in the file tree")

    n = getattr(repo, "releases_count", None)
    if n is None:
        parts["releases"] = _part(None, "releases not fetched")
    else:
        parts["releases"] = _part(0.0 if n == 0 else 0.6 if n < 3 else 1.0, f"{n} releases")

    opened = (getattr(repo, "open_issues", None) or 0) + (getattr(repo, "open_prs", None) or 0)
    closed = (getattr(repo, "closed_issues", None) or 0) + (getattr(repo, "merged_prs", None) or 0)
    seen = any(getattr(repo, k, None) is not None for k in ("open_issues", "closed_issues", "open_prs", "merged_prs"))
    if not seen:
        parts["issues"] = _part(None, "issues not fetched")
    elif opened + closed == 0:
        parts["issues"] = _part(None, "no issues or pull requests to judge by")
    else:
        parts["issues"] = _part(closed / (opened + closed), f"{closed} closed or merged, {opened} open")

    lic = repo.license
    parts["license"] = _part(1.0, f"licence {lic}") if lic else _part(0.0, "no licence")

    tree_manifest = _tree_has(names or [], _MANIFESTS)
    if deps:
        parts["manifest"] = _part(1.0, f"manifest {sorted(deps)[0]}")
    elif tree_manifest:
        parts["manifest"] = _part(1.0, f"manifest {tree_manifest}")
    elif deps is not None or names is not None:
        parts["manifest"] = _part(0.0, "no package manifest found")
    else:
        parts["manifest"] = _part(None, "manifest not fetched")

    hit = _tree_has(names or [], _DOCS)
    if hit:
        parts["docs"] = _part(1.0, f"'{hit}' in the file tree")
    elif getattr(repo, "homepage", None):
        parts["docs"] = _part(1.0, "has a homepage")
    elif names is not None:
        parts["docs"] = _part(0.0, "no docs folder")
    else:
        parts["docs"] = _part(None, "file tree not fetched")

    if names is None:
        parts["examples"] = _part(None, "file tree not fetched")
    else:
        hit = _tree_has(names, _EXAMPLES)
        parts["examples"] = _part(1.0, f"'{hit}' in the file tree") if hit else _part(0.0, "no examples folder")

    desc = (repo.description or "").strip()
    if not desc:
        parts["description"] = _part(0.0, "no description")
    else:
        parts["description"] = _part(1.0 if len(desc) >= 20 else 0.5, f"description of {len(desc)} characters")

    topics = _loads(repo.topics)
    if topics is None:
        parts["topics"] = _part(None, "topics not fetched")
    else:
        k = len(topics)
        parts["topics"] = _part(1.0 if k >= 3 else 0.5 if k else 0.0, f"{k} topics")
    return parts


def craft_score(parts: dict) -> tuple[float | None, float]:
    """(score, coverage). Score is the weighted mean of the observable parts; None if none were."""
    known = [(WEIGHTS[k], p["score"]) for k, p in parts.items() if p["score"] is not None]
    total = sum(WEIGHTS.values())
    seen = sum(w for w, _ in known)
    if not seen:
        return None, 0.0
    return round(sum(w * s for w, s in known) / seen, 4), round(seen / total, 3)


def score_repo(repo) -> tuple[float | None, str]:
    """Compute the craft score for one repo: (quality_score, quality_parts JSON)."""
    parts = craft_parts(repo)
    score, coverage = craft_score(parts)
    doc = {
        "version": VERSION,
        "score": score,
        "coverage": coverage,
        "parts": {k: {"score": p["score"], "weight": WEIGHTS[k], "why": p["why"]} for k, p in parts.items()},
    }
    return score, json.dumps(doc, ensure_ascii=False, separators=(",", ":"))
