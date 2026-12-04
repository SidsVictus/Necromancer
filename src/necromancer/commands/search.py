"""necromancer search: find eligible projects by what they do."""
from __future__ import annotations

import time

import typer
from rich.console import Console
from rich.table import Table

console = Console()


def search(
    query: str = typer.Argument(..., help='What you are looking for, e.g. "background job queue for node".'),
    lang: str | None = typer.Option(None, "--lang", "-l", help="Only this language (e.g. Rust)."),
    domain: str | None = typer.Option(None, "--domain", "-d", help="Only this domain (its slug)."),
    k: int = typer.Option(10, "-k", "--limit", help="How many results."),
    similar: bool = typer.Option(False, "--similar", help="Treat QUERY as owner/name and list projects like it."),
) -> None:
    """Hybrid search (meaning plus exact words) over maintained and complete projects."""
    from necromancer.db.session import init_db
    from necromancer.search.service import search_repos, similar_repos

    init_db()
    started = time.perf_counter()
    if similar:
        repos = similar_repos(query, limit=k)
        hits = [{"repo": r, "score": None, "why": ""} for r in repos]
    else:
        hits = search_repos(query, language=lang, domain=domain, limit=k)
    took = (time.perf_counter() - started) * 1000
    if not hits:
        console.print("Nothing found.")
        return
    table = Table(show_lines=True)
    table.add_column("#", justify="right")
    table.add_column("Repo")
    table.add_column("Lang")
    table.add_column("Domain")
    table.add_column("Score", justify="right")
    table.add_column("Why")
    for n, h in enumerate(hits, 1):
        r = h["repo"]
        table.add_row(
            str(n),
            r.get("full_name", ""),
            r.get("language") or "",
            r.get("domain") or "",
            "" if h["score"] is None else f"{h['score']:.2f}",
            h["why"] or (r.get("description") or "")[:100],
        )
    console.print(table)
    console.print(f"[dim]{len(hits)} results in {took:.0f} ms[/dim]")


def register(app: typer.Typer) -> None:
    app.command("search")(search)
