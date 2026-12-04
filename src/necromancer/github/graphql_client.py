"""GitHub GraphQL client — fetch repo details in 1 point/query."""
import asyncio
import json
from typing import Optional
import httpx
from loguru import logger

from necromancer.config import settings


# Language -> dependency file paths (1-2 files max to keep query small)
DEP_FILES_BY_LANG = {
    "Python": ["requirements.txt", "pyproject.toml"],
    "JavaScript": ["package.json"],
    "TypeScript": ["package.json"],
    "Go": ["go.mod"],
    "Rust": ["Cargo.toml"],
    "Java": ["pom.xml", "build.gradle"],
    "C#": ["*.csproj"],
    "C++": ["CMakeLists.txt"],
    "Ruby": ["Gemfile"],
    "PHP": ["composer.json"],
}

# Fallback for unknown languages — try common manifests
DEFAULT_DEP_FILES = ["package.json", "requirements.txt", "go.mod", "Cargo.toml"]


def build_graphql_query(languages: list[str] | None = None) -> str:
    """Build a GraphQL query with language-conditional dependency file fetching.

    This query costs exactly 1 point regardless of how many fields are requested.
    We use @include/@skip directives to fetch only relevant dependency files.
    """
    # Determine which dep files to include based on languages
    if languages:
        dep_files = set()
        for lang in languages:
            dep_files.update(DEP_FILES_BY_LANG.get(lang, DEFAULT_DEP_FILES))
        dep_files = sorted(dep_files)[:3]  # Max 3 files to keep query small
    else:
        dep_files = ["package.json", "requirements.txt", "go.mod"]

    # Build the dependency file subquery
    dep_queries = []
    for i, fpath in enumerate(dep_files):
        safe_name = f"dep{i}"
        dep_queries.append(f'''
        {safe_name}: object(expression: "HEAD:{fpath}") {{
          ... on Blob {{
            text
          }}
        }}''')

    dep_block = "\n".join(dep_queries)

    query = f'''
    query($owner: String!, $name: String!) {{
      repository(owner: $owner, name: $name) {{
        description
        stargazerCount
        primaryLanguage {{ name }}
        createdAt
        pushedAt
        isArchived
        isFork
        licenseInfo {{ spdxId }}
        repositoryTopics(first: 10) {{
          nodes {{
            topic {{ name }}
          }}
        }}
        defaultBranchRef {{
          name
        }}
        readme: object(expression: "HEAD:README.md") {{
          ... on Blob {{
            text
          }}
        }}
        defaultBranchRef {{
          name
          target {{
            ... on Commit {{
              tree {{
                entries {{
                  name
                  type
                }}
              }}
            }}
          }}
        }}
        {dep_block}
        issues(states: OPEN, first: 3) {{
          nodes {{
            title
            body
          }}
        }}
      }}
      rateLimit {{
        remaining
        cost
      }}
    }}
    '''
    return query


def format_file_tree(entries: list[dict] | None, limit: int = 30) -> str | None:
    """Compact one-line listing of a repo's top-level entries.

    Dirs get a trailing slash and sort before files, so the same repo always
    renders the same string (benchmark reproducibility). Fetched in the same
    GraphQL query as the README, so it costs no extra rate-limit points.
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


class GraphQLClient:
    """GitHub GraphQL API client. Costs 1 point per query."""

    def __init__(self):
        self.tokens = settings.github_token_list
        if not self.tokens:
            raise ValueError("No GitHub tokens configured")
        self.token_index = 0
        self.client = httpx.AsyncClient(
            base_url="https://api.github.com",
            timeout=30.0,
            headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
        )
        self._last_request_end = 0.0
        self._min_interval = 0.35  # ~170 req/min, safe for GraphQL (5000/hr)

    def _get_token(self) -> str:
        return self.tokens[self.token_index % len(self.tokens)]

    async def _paced_request(self, payload: dict) -> httpx.Response:
        """Make a request with pacing between calls."""
        now = asyncio.get_event_loop().time()
        wait = self._min_interval - (now - self._last_request_end)
        if wait > 0:
            await asyncio.sleep(wait)

        headers = {
            "Authorization": f"Bearer {self._get_token()}",
            "Content-Type": "application/json",
        }
        resp = await self.client.post("/graphql", json=payload, headers=headers)
        self._last_request_end = asyncio.get_event_loop().time()

        # Handle rate limits
        if resp.status_code in (403, 429):
            retry_after = resp.headers.get("Retry-After", "60")
            logger.warning(f"GraphQL rate limited, waiting {retry_after}s")
            await asyncio.sleep(min(int(retry_after), 300))
            return await self._paced_request(payload)

        resp.raise_for_status()
        return resp

    async def fetch_repo(self, owner: str, name: str, languages: list[str] | None = None) -> Optional[dict]:
        """Fetch repo details via GraphQL. Returns parsed data or None on error."""
        query = build_graphql_query(languages)
        payload = {
            "query": query,
            "variables": {"owner": owner, "name": name},
        }

        try:
            resp = await self._paced_request(payload)
            data = resp.json()

            if "errors" in data:
                # GraphQL errors (e.g., not found)
                logger.debug(f"GraphQL errors for {owner}/{name}: {data['errors']}")
                return None

            repo_data = data.get("data", {}).get("repository")
            if not repo_data:
                return None

            # Extract dependency files
            deps = {}
            for key, val in repo_data.items():
                if key.startswith("dep") and val and val.get("text"):
                    # Determine filename from key index
                    idx = int(key[3:])
                    dep_files = DEP_FILES_BY_LANG.get(
                        languages[0] if languages else "", DEFAULT_DEP_FILES
                    )
                    fname = dep_files[idx] if idx < len(dep_files) else f"dep{idx}"
                    deps[fname] = val["text"]

            # Extract README
            readme_data = repo_data.get("readme")
            readme = readme_data.get("text") if readme_data and isinstance(readme_data, dict) else None

            # Extract issues
            issues_raw = repo_data.get("issues", {}).get("nodes", [])
            issues = [{"title": i.get("title", ""), "body": (i.get("body") or "")[:500]} for i in issues_raw]

            # Extract top-level file tree (root tree of the default branch)
            tree = ((repo_data.get("defaultBranchRef") or {}).get("target") or {}).get("tree") or {}
            file_tree = format_file_tree(tree.get("entries"))

            # Build result matching the REST format
            return {
                "description": repo_data.get("description"),
                "stars": repo_data.get("stargazerCount", 0),
                "language": (repo_data.get("primaryLanguage") or {}).get("name"),
                "created_at": repo_data.get("createdAt"),
                "pushed_at": repo_data.get("pushedAt"),
                "archived": repo_data.get("isArchived", False),
                "is_fork": repo_data.get("isFork", False),
                "license": (repo_data.get("licenseInfo") or {}).get("spdxId"),
                "topics": [
                    (n.get("topic") or {}).get("name")
                    for n in ((repo_data.get("repositoryTopics") or {}).get("nodes") or [])
                    if (n.get("topic") or {}).get("name")
                ],
                "default_branch": (repo_data.get("defaultBranchRef") or {}).get("name"),
                "readme": readme,
                "file_tree": file_tree,
                "deps": json.dumps(deps) if deps else None,
                "issues": issues,
                "rate_limit_remaining": data.get("data", {}).get("rateLimit", {}).get("remaining"),
                "rate_limit_cost": data.get("data", {}).get("rateLimit", {}).get("cost"),
            }

        except httpx.TimeoutException:
            logger.warning(f"GraphQL timeout for {owner}/{name}")
            return None
        except Exception as e:
            logger.error(f"GraphQL error for {owner}/{name}: {e}")
            return None

    async def fetch_repos_batch(self, repos: list[tuple[str, str]], languages: list[str] | None = None) -> list[Optional[dict]]:
        """Fetch multiple repos sequentially. Returns list of results (None for failures)."""
        results = []
        for owner, name in repos:
            result = await self.fetch_repo(owner, name, languages)
            results.append(result)
        return results

    async def close(self):
        await self.client.aclose()
