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
from necromancer.github.client import GitHubClient, get_github_client
from necromancer.utils.deps import parse_dependencies
from necromancer.utils.heuristic_filter import heuristic_classify, should_skip_llm

app = typer.Typer()
console = Console()

MANIFEST_FILES = [
    "package.json",
    "requirements.txt",
    "pyproject.toml",
    "Cargo.toml",
    "go.mod",
    "pom.xml",
    "build.gradle",
    "composer.json",
]

LANGUAGES = ["Python", "JavaScript", "TypeScript", "Go", "Rust", "Java", "C#", "C++", "Ruby", "PHP"]

STAR_BUCKETS = [(10, 50), (50, 200), (200, 1000), (1000, 5000)]


def parse_github_dt(value: str | None) -> datetime | None:
    """Parse GitHub ISO datetime string to Python datetime."""
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        try:
            return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ")
        except ValueError:
            return None


async def fetch_repo_full(client: GitHubClient, owner: str, name: str) -> Optional[dict]:
    try:
        repo_data = await client.get_repo(owner, name)
        readme = await client.get_readme(owner, name)
        issues = await client.get_issues(owner, name, per_page=20)

        deps = {}
        for manifest in MANIFEST_FILES:
            content = await client.get_file_content(owner, name, manifest)
            if content:
                parsed = parse_dependencies(manifest, content)
                if parsed:
                    deps[manifest] = parsed
                break

        return {
            "github_id": repo_data["id"],
            "full_name": repo_data["full_name"],
            "description": repo_data["description"],
            "stars": repo_data["stargazers_count"],
            "language": repo_data["language"],
            "topics": json.dumps(repo_data.get("topics", [])),
            "pushed_at": parse_github_dt(repo_data["pushed_at"]),
            "created_at": parse_github_dt(repo_data["created_at"]),
            "license": repo_data.get("license", {}).get("spdx_id") if repo_data.get("license") else None,
            "size_kb": repo_data["size"],
            "default_branch": repo_data["default_branch"],
            "readme": readme,
            "deps": json.dumps(deps) if deps else None,
            "archived": repo_data.get("archived", False),
        }
    except Exception as e:
        console.print(f"[red]Error fetching {owner}/{name}: {e}[/red]")
        return None


async def search_and_store(language: str, target_per_bucket: int, client: GitHubClient):
    """Trawler: fetch repos across star buckets, run heuristic, store with final or UNKNOWN status."""
    stored = 0
    heuristic_skip = 0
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
            task = progress.add_task(f"Fetching {language} repos", total=total_target)

            for lo, hi in STAR_BUCKETS:
                query = f"language:{language} stars:{lo}..{hi} fork:false archived:false"
                bucket_stored = 0
                page = 1

                while bucket_stored < target_per_bucket:
                    result = await client.search_repos(
                        query, per_page=100, page=page, sort="updated", order="desc"
                    )
                    items = result.get("items", [])
                    if not items:
                        break

                    for item in items:
                        if bucket_stored >= target_per_bucket:
                            break

                        gid = item["id"]
                        if gid in seen_ids:
                            continue
                        seen_ids.add(gid)

                        full = await fetch_repo_full(client, item["owner"]["login"], item["name"])
                        if full and full.get("readme"):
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

                    page += 1
                    await asyncio.sleep(1)

            session.commit()

    if all_stars:
        all_stars.sort()
        min_s, max_s, med_s = min(all_stars), max(all_stars), all_stars[len(all_stars) // 2]
        console.print(
            f"[cyan]{language}: {stored} repos, stars min={min_s} max={max_s} median={med_s}[/cyan]"
        )

    console.print(f"[yellow]Heuristic skipped {heuristic_skip} {language} repos (no LLM needed)[/yellow]")
    return all_stars


async def run_fetch(languages: list[str], per_bucket: int):
    init_db()
    total_per_lang = per_bucket * len(STAR_BUCKETS)
    console.print(f"[green]Starting trawler for {len(languages)} languages, {total_per_lang} each (4 star buckets)[/green]")

    client = GitHubClient()
    all_stars = []
    try:
        for lang in languages:
            stars = await search_and_store(lang, per_bucket, client)
            all_stars.extend(stars)
    finally:
        await client.close()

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