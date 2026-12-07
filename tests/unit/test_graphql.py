from necromancer.github.graphql_client import build_graphql_query, format_file_tree


class TestFormatTree:
    def test_dirs_sort_first_with_slash(self):
        entries = [
            {"name": "README.md", "type": "BLOB"},
            {"name": "src", "type": "TREE"},
            {"name": "app.py", "type": "blob"},
            {"name": "tests", "type": "tree"},
        ]
        assert format_file_tree(entries) == "src/, tests/, README.md, app.py"

    def test_limit_appends_overflow_note(self):
        entries = [{"name": f"f{i}", "type": "BLOB"} for i in range(6)]
        assert format_file_tree(entries, limit=3) == "f0, f1, f2 (+3 more)"

    def test_empty_returns_none(self):
        assert format_file_tree([]) is None
        assert format_file_tree(None) is None

    def test_unknown_type_treated_as_file(self):
        assert format_file_tree([{"name": "weird", "type": "SUBMODULE"}]) == "weird"


class TestBuildQuery:
    def test_query_asks_for_tree_and_topics(self):
        query = build_graphql_query()
        assert "defaultBranchRef" in query
        assert "repositoryTopics" in query
        assert "entries" in query


# --- The extended query, parsing and the client, all offline -------------

import asyncio
import json

import httpx
import pytest

from necromancer.github.client import TOKEN_REJECTED_MESSAGE, RateLimitError, TokenRejectedError
from necromancer.github.graphql_client import (
    README_PATHS,
    GraphQLClient,
    build_batch_query,
    dep_files_for,
    parse_repo_node,
)


def node(**over):
    """A repository block shaped like GitHub's answer."""
    base = {
        "databaseId": 42, "nameWithOwner": "o/r", "description": "A tool", "homepageUrl": "",
        "stargazerCount": 120, "forkCount": 7, "isFork": False, "isArchived": False, "isEmpty": False,
        "diskUsage": 880, "createdAt": "2019-03-01T10:00:00Z", "pushedAt": "2023-01-02T03:04:05Z",
        "hasIssuesEnabled": True, "primaryLanguage": {"name": "Python"}, "licenseInfo": {"spdxId": "MIT"},
        "repositoryTopics": {"nodes": [{"topic": {"name": "cli"}}]},
        "openIssues": {"totalCount": 3}, "closedIssues": {"totalCount": 40},
        "openPRs": {"totalCount": 1}, "mergedPRs": {"totalCount": 25},
        "releases": {"totalCount": 9, "nodes": [{"publishedAt": "2022-11-01T00:00:00Z", "createdAt": None}]},
        "recentIssues": {"nodes": [{"title": "Crash on start", "state": "CLOSED",
                                    "createdAt": "2022-10-01T00:00:00Z", "closedAt": "2022-10-03T00:00:00Z"}]},
        "defaultBranchRef": {"name": "main", "target": {
            "yearCommits": {"totalCount": 0}, "allCommits": {"totalCount": 512},
            "tree": {"entries": [{"name": "src", "type": "tree"}, {"name": "setup.py", "type": "blob"}]}}},
    }
    for i in range(len(README_PATHS)):
        base[f"readme{i}"] = None
    base.update(over)
    return base


class TestExtendedQuery:
    def test_asks_for_every_evidence_field(self):
        q = build_batch_query([("o", "r", [])])
        for field in ("openIssues", "closedIssues", "openPRs", "mergedPRs", "releases", "yearCommits",
                      "allCommits", "forkCount", "isFork", "homepageUrl", "diskUsage", "recentIssues",
                      "tree", "rateLimit", "databaseId"):
            assert field in q

    def test_every_readme_name_is_aliased(self):
        q = build_batch_query([("o", "r", [])])
        for path in ("README.md", "README.rst", "readme.md", "README", "README.txt", "README.markdown",
                     "docs/README.md"):
            assert f'"HEAD:{path}"' in q

    def test_batch_aliases_each_repo(self):
        q = build_batch_query([("a", "x", []), ("b", "y", ["go.mod"])])
        assert 'r0: repository(owner: "a", name: "x")' in q
        assert 'r1: repository(owner: "b", name: "y")' in q
        assert '"HEAD:go.mod"' in q

    def test_names_are_escaped(self):
        q = build_batch_query([('we"ird', "x", [])])
        assert 'owner: "we\\"ird"' in q

    def test_unknown_language_gets_no_manifests(self):
        assert dep_files_for("Zig") == []
        assert dep_files_for(None) == []
        assert "dep0" not in build_batch_query([("o", "r", dep_files_for("Zig"))])


class TestParse:
    def test_evidence_fields(self):
        out = parse_repo_node(node(), [])
        assert out["github_id"] == 42
        assert (out["open_issues"], out["closed_issues"]) == (3, 40)
        assert (out["open_prs"], out["merged_prs"]) == (1, 25)
        assert (out["releases_count"], out["last_release_at"]) == (9, "2022-11-01T00:00:00Z")
        assert (out["commits_last_year"], out["total_commits"]) == (0, 512)
        assert out["forks"] == 7 and out["size_kb"] == 880 and out["is_fork"] is False
        assert out["file_tree"] == "src/, setup.py"
        assert out["recent_issues"] == [{"title": "Crash on start", "state": "CLOSED",
                                         "created": "2022-10-01", "closed": "2022-10-03"}]
        assert out["homepage"] is None  # blank string is not a homepage

    def test_issues_switched_off_means_none_not_zero(self):
        out = parse_repo_node(node(hasIssuesEnabled=False, openIssues={"totalCount": 0}), [])
        assert out["open_issues"] is None and out["closed_issues"] is None and out["recent_issues"] is None

    def test_empty_repo_has_no_commit_counts(self):
        out = parse_repo_node(node(defaultBranchRef=None), [])
        assert out["total_commits"] is None and out["commits_last_year"] is None and out["file_tree"] is None

    def test_rst_readme_found_and_path_recorded(self):
        i = README_PATHS.index("README.rst")
        out = parse_repo_node(node(**{f"readme{i}": {"text": "Tool\n====\n\nDoes things."}}), [])
        assert out["readme_path"] == "README.rst"
        assert out["readme"].startswith("Tool")

    def test_preferred_readme_wins(self):
        md, rst = README_PATHS.index("README.md"), README_PATHS.index("README.rst")
        out = parse_repo_node(node(**{f"readme{md}": {"text": "# md"}, f"readme{rst}": {"text": "rst"}}), [])
        assert out["readme_path"] == "README.md"

    def test_manifests_are_labelled_by_the_list_that_built_the_query(self):
        """Bug 6.4: pyproject.toml used to be parsed as requirements.txt."""
        files = dep_files_for("Python")
        assert files == ["requirements.txt", "pyproject.toml"]
        out = parse_repo_node(node(dep1={"text": "[project]\nname='x'"}), files)
        assert json.loads(out["deps"]) == {"pyproject.toml": "[project]\nname='x'"}

    def test_missing_repo(self):
        assert parse_repo_node(None, []) is None


def _client(handler, **kw):
    kw.setdefault("min_interval", 0)
    return GraphQLClient(transport=httpx.MockTransport(handler), tokens=kw.pop("tokens", ["t1"]), **kw)


def _answer(data: dict, cost=1, errors=None):
    body = {"data": {**data, "rateLimit": {"cost": cost, "remaining": 4990, "limit": 5000,
                                           "resetAt": "2030-01-01T00:00:00Z"}}}
    if errors:
        body["errors"] = errors
    return httpx.Response(200, json=body)


class TestClient:
    def test_batch_returns_one_entry_per_repo_and_records_cost(self):
        seen = {}

        def handler(request):
            seen["query"] = json.loads(request.content)["query"]
            return _answer({"r0": node(), "r1": None},
                           errors=[{"type": "NOT_FOUND", "path": ["r1"], "message": "gone"}])

        async def go():
            c = _client(handler)
            try:
                return await c.fetch_many([("o", "r", "Python"), ("gone", "x", "Go")]), c
            finally:
                await c.close()

        results, c = asyncio.run(go())
        assert results[0]["github_id"] == 42 and results[1] is None
        assert c.last_cost == 1 and c.total_cost == 1 and c.remaining == 4990
        assert '"HEAD:go.mod"' in seen["query"] and '"HEAD:pyproject.toml"' in seen["query"]

    def test_rejected_token_stops_with_one_clear_error(self):
        calls = []

        def handler(request):
            calls.append(request.headers["Authorization"])
            return httpx.Response(401, json={"message": "Bad credentials"})

        async def go():
            c = _client(handler, tokens=["a", "b", "c"])
            try:
                await c.fetch_many([("o", "r", None)])
            finally:
                await c.close()

        with pytest.raises(TokenRejectedError) as exc:
            asyncio.run(go())
        assert str(exc.value) == TOKEN_REJECTED_MESSAGE
        assert calls == ["Bearer a", "Bearer b", "Bearer c"]  # each token tried once, then stop

    def test_fetch_repo_does_not_swallow_a_dead_token(self):
        async def go():
            c = _client(lambda r: httpx.Response(401))
            try:
                await c.fetch_repo("o", "r", ["Python"])
            finally:
                await c.close()

        with pytest.raises(TokenRejectedError):
            asyncio.run(go())

    def test_long_rate_limit_stops_cleanly(self):
        def handler(request):
            return httpx.Response(403, headers={"Retry-After": "3600"}, json={"message": "secondary rate limit"})

        async def go():
            c = _client(handler, max_wait=10)
            try:
                await c.fetch_many([("o", "r", None)])
            finally:
                await c.close()

        with pytest.raises(RateLimitError):
            asyncio.run(go())

    def test_short_rate_limit_is_waited_out(self, monkeypatch):
        answers = [httpx.Response(429, headers={"Retry-After": "1"}), _answer({"r0": node()})]
        monkeypatch.setattr(asyncio, "sleep", _no_sleep)

        async def go():
            c = _client(lambda r: answers.pop(0))
            try:
                return await c.fetch_many([("o", "r", None)])
            finally:
                await c.close()

        assert asyncio.run(go())[0]["github_id"] == 42

    def test_timeout_on_a_batch_splits_it(self, monkeypatch):
        monkeypatch.setattr(asyncio, "sleep", _no_sleep)

        def handler(request):
            q = json.loads(request.content)["query"]
            if "r1: repository" in q:
                return httpx.Response(502)
            return _answer({"r0": node(nameWithOwner=q.split('owner: "')[1].split('"')[0])})

        async def go():
            c = _client(handler)
            try:
                return await c.fetch_many([("a", "x", None), ("b", "y", None), ("c", "z", None)])
            finally:
                await c.close()

        results = asyncio.run(go())
        assert [r["full_name"] for r in results] == ["a", "b", "c"]

    def test_low_budget_waits_or_stops(self):
        async def go():
            c = _client(lambda r: _answer({"r0": node()}), max_wait=5, reserve_points=500)
            c.remaining, c.reset_at = 10, "2999-01-01T00:00:00Z"
            try:
                await c.fetch_many([("o", "r", None)])
            finally:
                await c.close()

        with pytest.raises(RateLimitError):
            asyncio.run(go())


_real_sleep = asyncio.sleep


async def _no_sleep(_seconds=0, *a, **k):
    await _real_sleep(0)
