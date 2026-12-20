"""GitHub GraphQL client: everything we store about a repo in one query.

One repository block asks for the metadata, the evidence the Archivist reads
(issue, PR, release and commit counts, recent issue titles), the top-level
file tree, the README under any of its usual names, and the dependency
manifests for the repo's language. Several repositories can be aliased into
one query (``r0``, ``r1``, ...); GitHub charges by connections requested, so a
batch of about ten still costs one point. See ``measure`` in
``necromancer.commands.corpus`` for the measured numbers.

Values we could not fetch come back as None, never as a made-up 0.
"""
import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx
from loguru import logger

from necromancer.config import settings
from necromancer.github.client import (
    DEFAULT_MAX_WAIT,
    RateLimitError,
    TokenRejectedError,
    is_rate_limited,
    rate_limit_wait,
)

#: Manifests we know how to parse (see utils/deps.py), by primary language.
#: A language not listed here simply gets no manifests: nothing in the fetch
#: path depends on a fixed set of languages.
DEP_FILES_BY_LANG: dict[str, list[str]] = {
    "Python": ["requirements.txt", "pyproject.toml"],
    "JavaScript": ["package.json"],
    "TypeScript": ["package.json"],
    "Vue": ["package.json"],
    "Svelte": ["package.json"],
    "Go": ["go.mod"],
    "Rust": ["Cargo.toml"],
    "Java": ["pom.xml", "build.gradle", "build.gradle.kts"],
    "Kotlin": ["build.gradle.kts", "build.gradle", "pom.xml"],
    "Scala": ["build.gradle", "pom.xml"],
    "Groovy": ["build.gradle"],
    "Ruby": ["Gemfile"],
    "PHP": ["composer.json"],
    "Swift": ["Package.swift"],
    "C": ["vcpkg.json", "conanfile.txt"],
    "C++": ["vcpkg.json", "conanfile.txt"],
    "Dart": ["pubspec.yaml"],
}

#: README names to try, in the order we prefer them. All are asked for in the
#: same query (object lookups cost no points); the first one found wins.
README_PATHS: list[str] = [
    "README.md", "readme.md", "Readme.md", "README.markdown", "README.rst", "readme.rst",
    "README.txt", "readme.txt", "README",
    # Other names seen on real READMEs that the list above missed (census check, 20 Dec 2026)
    "README.MD", "ReadMe.md", "readme.MD", "README.rdoc", "README.adoc", "README.asciidoc", "README.org",
    "Readme.txt", "README.TXT", "Readme", "readme", "Readme.markdown", "README.mediawiki",
    "docs/README.md", ".github/README.md", "docs/README.rst",
]

#: How many recent issues to keep (title and state).
RECENT_ISSUES = 5

#: Hard cap on stored README length: a few link dumps run to megabytes.
README_MAX_CHARS = 200_000


def dep_files_for(language: str | None) -> list[str]:
    return list(DEP_FILES_BY_LANG.get(language or "", []))


def _gql_str(value: str) -> str:
    """A GraphQL string literal (JSON escaping is valid GraphQL)."""
    return json.dumps(value)


REPO_FRAGMENT = f"""
fragment RepoFields on Repository {{
  databaseId
  nameWithOwner
  description
  homepageUrl
  stargazerCount
  forkCount
  isFork
  isArchived
  isEmpty
  diskUsage
  createdAt
  pushedAt
  hasIssuesEnabled
  primaryLanguage {{ name }}
  licenseInfo {{ spdxId }}
  repositoryTopics(first: 10) {{ nodes {{ topic {{ name }} }} }}
  openIssues: issues(states: OPEN) {{ totalCount }}
  closedIssues: issues(states: CLOSED) {{ totalCount }}
  openPRs: pullRequests(states: OPEN) {{ totalCount }}
  mergedPRs: pullRequests(states: MERGED) {{ totalCount }}
  releases(first: 1, orderBy: {{field: CREATED_AT, direction: DESC}}) {{
    totalCount
    nodes {{ publishedAt createdAt }}
  }}
  recentIssues: issues(first: {RECENT_ISSUES}, orderBy: {{field: CREATED_AT, direction: DESC}}) {{
    nodes {{ title state createdAt closedAt }}
  }}
  defaultBranchRef {{
    name
    target {{
      ... on Commit {{
        yearCommits: history(since: $since) {{ totalCount }}
        allCommits: history {{ totalCount }}
        tree {{ entries {{ name type }} }}
      }}
    }}
  }}
{chr(10).join(f'  readme{i}: object(expression: {_gql_str("HEAD:" + p)}) {{ ... on Blob {{ text }} }}' for i, p in enumerate(README_PATHS))}
}}
"""


def _repo_block(alias: str, owner: str, name: str, dep_files: list[str]) -> str:
    deps = "".join(
        f"\n    dep{i}: object(expression: {_gql_str('HEAD:' + f)}) {{ ... on Blob {{ text }} }}"
        for i, f in enumerate(dep_files)
    )
    return (
        f"  {alias}: repository(owner: {_gql_str(owner)}, name: {_gql_str(name)}) {{\n"
        f"    ...RepoFields{deps}\n  }}"
    )


def build_batch_query(targets: list[tuple[str, str, list[str]]]) -> str:
    """Query for several repos at once. ``targets`` is [(owner, name, dep_files)].

    Repo i comes back under alias ``r{i}``; its manifests under ``dep{j}``,
    where j indexes that repo's own ``dep_files`` list (the same list is used
    to label the answers, so manifests can never be swapped).
    """
    blocks = "\n".join(_repo_block(f"r{i}", o, n, d) for i, (o, n, d) in enumerate(targets))
    return (
        "query($since: GitTimestamp!) {\n"
        f"{blocks}\n"
        "  rateLimit { cost remaining limit resetAt }\n"
        "}\n" + REPO_FRAGMENT
    )


def build_graphql_query(languages: list[str] | None = None, owner: str = "OWNER", name: str = "NAME") -> str:
    """Single-repo query (kept for callers and tests that build one directly)."""
    dep_files: list[str] = []
    for lang in languages or []:
        for f in dep_files_for(lang):
            if f not in dep_files:
                dep_files.append(f)
    return build_batch_query([(owner, name, dep_files)])


def format_file_tree(entries: list[dict] | None, limit: int = 30) -> str | None:
    """Compact one-line listing of a repo's top-level entries.

    Dirs get a trailing slash and sort before files, so the same repo always
    renders the same string (benchmark reproducibility).
    """
    if not entries:
        return None
    dirs = sorted(e["name"] for e in entries if (e.get("type") or "").lower() == "tree")
    others = sorted(e["name"] for e in entries if (e.get("type") or "").lower() != "tree")
    items = [f"{d}/" for d in dirs] + others
    shown = items[:limit]
    out = ", ".join(shown)
    if len(items) > len(shown):
        out += f" (+{len(items) - len(shown)} more)"
    return out


def _count(conn: dict | None) -> int | None:
    if not isinstance(conn, dict):
        return None
    value = conn.get("totalCount")
    return value if isinstance(value, int) else None


def parse_repo_node(node: dict | None, dep_files: list[str]) -> dict | None:
    """Turn one ``repository`` block into the flat dict the store layer uses.

    Keeps the keys the older callers read (description, stars, readme,
    file_tree, deps as raw manifest texts, ...) and adds the evidence fields.
    Dates stay as GitHub's ISO strings here.
    """
    if not node:
        return None

    readme = readme_path = None
    for i, path in enumerate(README_PATHS):
        blob = node.get(f"readme{i}")
        text = blob.get("text") if isinstance(blob, dict) else None
        if text and text.strip():
            readme, readme_path = text[:README_MAX_CHARS], path
            break

    deps: dict[str, str] = {}
    for i, fname in enumerate(dep_files):
        blob = node.get(f"dep{i}")
        text = blob.get("text") if isinstance(blob, dict) else None
        if text:
            deps[fname] = text

    branch = node.get("defaultBranchRef") or {}
    commit = branch.get("target") or {}
    tree = commit.get("tree") or {}

    issues_on = node.get("hasIssuesEnabled")
    recent = None
    if issues_on is not False:
        nodes = ((node.get("recentIssues") or {}).get("nodes")) or []
        recent = [
            {
                "title": (n.get("title") or "")[:200],
                "state": n.get("state"),
                "created": (n.get("createdAt") or "")[:10] or None,
                "closed": (n.get("closedAt") or "")[:10] or None,
            }
            for n in nodes if n
        ]

    releases = node.get("releases") or {}
    rel_nodes = releases.get("nodes") or []
    last_release = None
    if rel_nodes and rel_nodes[0]:
        last_release = rel_nodes[0].get("publishedAt") or rel_nodes[0].get("createdAt")

    topics = [
        (n.get("topic") or {}).get("name")
        for n in ((node.get("repositoryTopics") or {}).get("nodes") or [])
        if n and (n.get("topic") or {}).get("name")
    ]

    return {
        "github_id": node.get("databaseId"),
        "full_name": node.get("nameWithOwner"),
        "description": node.get("description"),
        "homepage": node.get("homepageUrl") or None,
        "stars": node.get("stargazerCount"),
        "forks": node.get("forkCount"),
        "is_fork": node.get("isFork"),
        "archived": node.get("isArchived", False),
        "is_empty": node.get("isEmpty"),
        "size_kb": node.get("diskUsage"),
        "created_at": node.get("createdAt"),
        "pushed_at": node.get("pushedAt"),
        "language": (node.get("primaryLanguage") or {}).get("name"),
        "license": (node.get("licenseInfo") or {}).get("spdxId"),
        "topics": topics,
        "default_branch": branch.get("name"),
        "readme": readme,
        "readme_path": readme_path,
        "file_tree": format_file_tree(tree.get("entries")),
        "deps": json.dumps(deps) if deps else None,
        # Evidence. Issue numbers mean nothing when issues are switched off.
        "open_issues": _count(node.get("openIssues")) if issues_on is not False else None,
        "closed_issues": _count(node.get("closedIssues")) if issues_on is not False else None,
        "open_prs": _count(node.get("openPRs")),
        "merged_prs": _count(node.get("mergedPRs")),
        "releases_count": _count(releases),
        "last_release_at": last_release,
        "commits_last_year": _count(commit.get("yearCommits")),
        "total_commits": _count(commit.get("allCommits")),
        "recent_issues": recent,
        # Old key, same content: earlier callers looked for "issues".
        "issues": recent or [],
    }


class GraphQLError(RuntimeError):
    pass


class GraphQLClient:
    """GitHub GraphQL client with pacing, backoff and cost accounting."""

    def __init__(self, max_wait: float = DEFAULT_MAX_WAIT, max_retries: int = 4,
                 min_interval: float = 1.0, reserve_points: int = 500,
                 transport: httpx.AsyncBaseTransport | None = None, tokens: list[str] | None = None):
        self.tokens = tokens if tokens is not None else settings.github_token_list
        if not self.tokens:
            raise ValueError("No GitHub tokens configured")
        self.token_index = 0
        self.max_wait = max_wait
        self.max_retries = max_retries
        # Leave this many points of the hourly budget for anyone else using the token.
        self.reserve_points = reserve_points
        self.client = httpx.AsyncClient(
            base_url=settings.github_api_base,
            timeout=60.0,
            transport=transport,
            headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
        )
        self._last_request_end = 0.0
        self._min_interval = min_interval
        self.calls = 0
        self.total_cost = 0
        self.last_cost: int | None = None
        self.remaining: int | None = None
        self.reset_at: str | None = None

    def _get_token(self) -> str:
        return self.tokens[self.token_index % len(self.tokens)]

    async def _pace(self) -> None:
        wait = self._min_interval - (time.monotonic() - self._last_request_end)
        if wait > 0:
            await asyncio.sleep(wait)
        # Running low on the hourly budget: wait for the reset, or stop.
        if self.remaining is not None and self.remaining < self.reserve_points and self.reset_at:
            try:
                reset = datetime.fromisoformat(self.reset_at.replace("Z", "+00:00")).timestamp()
            except ValueError:
                reset = time.time() + 3600
            pause = max(reset - time.time(), 0) + 5
            if pause > self.max_wait:
                raise RateLimitError(f"GraphQL budget down to {self.remaining} points", reset_at=reset)
            logger.warning(f"GraphQL budget down to {self.remaining}; waiting {pause:.0f}s for the reset")
            await asyncio.sleep(pause)
            self.remaining = None

    async def query(self, query: str, variables: dict | None = None) -> dict:
        """Run one query. Returns the whole JSON body (data and errors)."""
        attempt = 0
        auth_failures = 0
        while True:
            await self._pace()
            headers = {"Authorization": f"Bearer {self._get_token()}"}
            try:
                resp = await self.client.post("/graphql", json={"query": query, "variables": variables or {}},
                                              headers=headers)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                self._last_request_end = time.monotonic()
                if attempt >= self.max_retries:
                    raise GraphQLError(f"GraphQL transport failure: {type(exc).__name__}") from exc
                attempt += 1
                await asyncio.sleep(5 * attempt)
                continue
            self._last_request_end = time.monotonic()
            self.calls += 1

            if is_rate_limited(resp):
                wait = rate_limit_wait(resp, attempt)
                if attempt >= self.max_retries or wait > self.max_wait:
                    raise RateLimitError(f"GraphQL rate limited (HTTP {resp.status_code}), asked to wait {wait:.0f}s")
                attempt += 1
                logger.warning(f"GraphQL rate limited (HTTP {resp.status_code}), waiting {wait:.0f}s")
                await asyncio.sleep(wait)
                continue
            if resp.status_code in (502, 503, 504):
                # Usually the query took too long on GitHub's side. The caller
                # can split the batch; we only retry a little here.
                raise GraphQLError(f"GraphQL HTTP {resp.status_code}")
            if resp.status_code == 401:
                auth_failures += 1
                if auth_failures >= len(self.tokens):
                    raise TokenRejectedError()
                self.token_index += 1
                continue
            resp.raise_for_status()
            body = resp.json()

            errors = body.get("errors") or []
            if any((e.get("type") == "RATE_LIMITED") for e in errors):
                wait = 60.0 * (2 ** attempt)
                if attempt >= self.max_retries or wait > self.max_wait:
                    raise RateLimitError("GraphQL RATE_LIMITED")
                attempt += 1
                await asyncio.sleep(wait)
                continue

            rl = (body.get("data") or {}).get("rateLimit") or {}
            if rl:
                self.last_cost = rl.get("cost")
                self.total_cost += rl.get("cost") or 0
                self.remaining = rl.get("remaining")
                self.reset_at = rl.get("resetAt")
            return body

    async def fetch_many(self, targets: list[tuple[str, str, str | None]]) -> list[dict | None]:
        """Fetch several repos in one query. ``targets`` is [(owner, name, language)].

        Returns one entry per target: the parsed dict, or None when GitHub had
        no such repo (deleted, renamed away, blocked). If GitHub times out on
        the batch, it is split in half and retried.
        """
        if not targets:
            return []
        with_deps = [(o, n, dep_files_for(lang)) for o, n, lang in targets]
        since = (datetime.now(timezone.utc) - timedelta(days=365)).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            body = await self.query(build_batch_query(with_deps), {"since": since})
        except GraphQLError:
            if len(targets) == 1:
                logger.warning(f"GraphQL failed for {targets[0][0]}/{targets[0][1]}")
                return [None]
            await asyncio.sleep(3)
            mid = len(targets) // 2
            return await self.fetch_many(targets[:mid]) + await self.fetch_many(targets[mid:])

        data = body.get("data") or {}
        for err in body.get("errors") or []:
            if err.get("type") not in ("NOT_FOUND", "FORBIDDEN"):
                logger.debug(f"GraphQL error: {err.get('type')} {err.get('message')}")
        return [parse_repo_node(data.get(f"r{i}"), deps) for i, (_, _, deps) in enumerate(with_deps)]

    async def fetch_repo(self, owner: str, name: str, languages: list[str] | None = None) -> Optional[dict]:
        """Fetch one repo. Returns the parsed dict or None on any failure."""
        lang = languages[0] if languages else None
        try:
            result = (await self.fetch_many([(owner, name, lang)]))[0]
        except (RateLimitError, TokenRejectedError):
            raise
        except Exception as e:
            logger.error(f"GraphQL error for {owner}/{name}: {e}")
            return None
        if result is not None:
            result["rate_limit_remaining"] = self.remaining
            result["rate_limit_cost"] = self.last_cost
        return result

    async def fetch_repos_batch(self, repos: list[tuple[str, str]], languages: list[str] | None = None) -> list[Optional[dict]]:
        lang = languages[0] if languages else None
        return await self.fetch_many([(o, n, lang) for o, n in repos])

    async def close(self):
        await self.client.aclose()
