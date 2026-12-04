"""Trawler: fetch repos via REST search + GraphQL details (1 point/query)."""
import asyncio
import json
from datetime import datetime
from pathlib import Path
from typing import Optional
import typer
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, TaskProgressColumn

from necromancer.config import settings
from necromancer.db.session import init_db, get_session
from necromancer.db.models import Repo, RepoStatus
from necromancer.github.client import GitHubClient
from necromancer.github.graphql_client import GraphQLClient
from necromancer.utils.deps import parse_dependencies
from necromancer.utils.heuristic_filter import heuristic_classify, should_skip_llm

app = typer.Typer()
console = Console()

MANIFEST_FILES = [
    "package.json", "requirements.txt", "pyproject.toml",
    "Cargo.toml", "go.mod", "pom.xml", "build.gradle", "composer.json",
]

LANGUAGES = ["Python", "JavaScript", "TypeScript", "Go", "Rust", "Java", "C#", "C++", "Ruby", "PHP"]

STAR_BUCKETS = [(10, 50), (50, 200), (200, 1000), (1000, 5000)]


def parse_github_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S.%fZ"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None


def parse_deps_from_graphql(deps_json: str | None, readme: str | None) -> dict:
    """Parse dependency files from GraphQL response."""
    if not deps_json:
        return {}
    try:
        raw_deps = json.loads(deps_json)
    except (json.JSONDecodeError, TypeError):
        return {}

    parsed = {}
    for fname, content in raw_deps.items():
        if content:
            result = parse_dependencies(fname, content)
            if result:
                parsed[fname] = result
    return parsed


async def search_repos_rest(language: str, lo: int, hi: int, client: GitHubClient, seen_ids: set[int]) -> list[dict]:
    """Search GitHub REST API for repos in a star bucket. Returns search items."""
    query = f"language:{language} stars:{lo}..{hi} fork:false archived:false"
    items = []
    page = 1
    max_pages = 5  # 5 pages × 100 = 500 candidates per bucket

    while page <= max_pages:
        result = await client.search_repos(query, per_page=100, page=page, sort="updated", order="desc")
        page_items = result.get("items", [])
        if not page_items:
            break

        for item in page_items:
            gid = item["id"]
            if gid not in seen_ids:
                items.append(item)
                seen_ids.add(gid)

        page += 1
        await asyncio.sleep(1)

    return items


async def fetch_and_store(
    language: str,
    target_per_bucket: int,
    rest_client: GitHubClient,
    gql_client: GraphQLClient,
):
    """Fetch repos: REST search + GraphQL details (1 point/query)."""
    stored = 0
    heuristic_skip = 0
    gql_calls = 0
    all_stars = []
    seen_ids: set[int] = set()

    total_target = target_per_bucket * len(STAR_BUCKETS)

    with get_session() as session:
        existing_ids = {r.github_id for r in session.query(Repo.github_id).all()}
        seen_ids.update(existing_ids)

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TaskProgressColumn(),
            console=console,
        ) as progress:
            task = progress.add_task(f"Fetching {language}", total=total_target)

            for lo, hi in STAR_BUCKETS:
                bucket_stored = 0

                # Step 1: REST search to find candidates
                items = await search_repos_rest(language, lo, hi, rest_client, seen_ids)

                # Step 2: Tier 1 filter on REST metadata (free)
                candidates = []
                for item in items:
                    if bucket_stored >= target_per_bucket:
                        break

                    # Tier 1: hard rejects on REST metadata
                    desc = (item.get("description") or "").lower()
                    if item.get("archived"):
                        continue
                    if any(marker in desc for marker in ["deprecated", "no longer maintained", "archived"]):
                        continue

                    candidates.append(item)

                # Step 3: GraphQL fetch for survivors (1 point each)
                for item in candidates:
                    if bucket_stored >= target_per_bucket:
                        break

                    owner = item["owner"]["login"]
                    name = item["name"]

                    gql_result = await gql_client.fetch_repo(owner, name, [language])
                    gql_calls += 1

                    if not gql_result:
                        continue

                    # Skip forks
                    if gql_result.get("is_fork"):
                        continue

                    # Parse dependencies from GraphQL response
                    deps = parse_deps_from_graphql(gql_result.get("deps"), gql_result.get("readme"))

                    # Build repo data matching DB schema
                    full = {
                        "github_id": item["id"],
                        "full_name": item["full_name"],
                        "description": gql_result.get("description") or item.get("description"),
                        "stars": gql_result.get("stars", 0),
                        "language": gql_result.get("language") or item.get("language"),
                        "topics": json.dumps(item.get("topics", [])),
                        "pushed_at": parse_github_dt(gql_result.get("pushed_at")),
                        "created_at": parse_github_dt(gql_result.get("created_at")),
                        "license": gql_result.get("license"),
                        "size_kb": item.get("size", 0),
                        "default_branch": gql_result.get("default_branch"),
                        "archived": gql_result.get("archived", False),
                        "readme": gql_result.get("readme"),
                        "deps": json.dumps(deps) if deps else None,
                    }

                    # Step 4: Tier 2 heuristic on GraphQL response (free)
                    temp_repo = Repo(**full, status=RepoStatus.UNKNOWN)
                    heuristic = heuristic_classify(temp_repo)

                    if should_skip_llm(heuristic):
                        full["status"] = heuristic.status
                        heuristic_skip += 1
                    else:
                        full["status"] = RepoStatus.UNKNOWN

                    repo = Repo(**full)
                    session.add(repo)
                    if stored % 50 == 0:
                        session.flush()
                    bucket_stored += 1
                    stored += 1
                    all_stars.append(full.get("stars", 0))
                    progress.update(task, advance=1)

            session.commit()

    if all_stars:
        all_stars.sort()
        min_s, max_s, med_s = min(all_stars), max(all_stars), all_stars[len(all_stars) // 2]
        console.print(
            f"[cyan]{language}: {stored} repos, stars min={min_s} max={max_s} median={med_s}[/cyan]"
        )

    console.print(f"[yellow]Heuristic skipped {heuristic_skip} repos (no LLM needed)[/yellow]")
    console.print(f"[dim]GraphQL calls: {gql_calls} ({gql_calls} points)[/dim]")
    return all_stars


async def run_fetch(languages: list[str], per_bucket: int):
    init_db()
    total_per_lang = per_bucket * len(STAR_BUCKETS)
    console.print(f"[green]Starting trawler: {len(languages)} languages, {total_per_lang} each[/green]")
    console.print("[dim]Pipeline: REST search -> Tier 1 filter -> GraphQL (1 pt/each) -> Tier 2 filter -> store[/dim]")

    rest_client = GitHubClient()
    gql_client = GraphQLClient()
    all_stars = []
    try:
        for lang in languages:
            stars = await fetch_and_store(lang, per_bucket, rest_client, gql_client)
            all_stars.extend(stars)
    finally:
        await rest_client.close()
        await gql_client.close()

    if all_stars:
        all_stars.sort()
        console.print(f"\n[bold green]CORPUS SUMMARY[/bold green]")
        console.print(f"  Total repos: {len(all_stars)}")
        console.print(f"  Stars: min={min(all_stars)} max={max(all_stars)} median={all_stars[len(all_stars)//2]}")

    console.print("[green]Trawling complete![/green]")


@app.command()
def main(
    languages: list[str] = typer.Option(LANGUAGES, "--lang", "-l", help="Languages to fetch"),
    per_bucket: int = typer.Option(250, "--per-bucket", "-n", help="Repos per star bucket per language"),
):
    asyncio.run(run_fetch(languages, per_bucket))


if __name__ == "__main__":
    app()
