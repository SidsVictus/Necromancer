"""Necromancer CLI — search and daily feed."""
import asyncio
import sys
import io
import typer
from rich.console import Console
from rich.table import Table

# Fix Windows console encoding for emojis
if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

from necromancer.config import settings
from necromancer.db.session import init_db

app = typer.Typer()
console = Console()


@app.command()
def search(
    query: str = typer.Argument(..., help="Natural language search query"),
    top_k: int = typer.Option(10, "--top", "-k", help="Number of results"),
    language: str = typer.Option(None, "--lang", "-l", help="Filter by language"),
):
    """Search for underrated GitHub repos by problem description."""
    init_db()
    from necromancer.search.orchestrator import search as do_search, SearchIntent
    from necromancer.embeddings.pipeline import EmbeddingPipeline

    async def _run():
        intent = SearchIntent(query=query, language=language)
        pipeline = EmbeddingPipeline()
        from necromancer.search.orchestrator import scout, filter_eligible, curator
        candidates = scout(intent, pipeline, top_k=min(top_k * 10, 200))
        eligible = filter_eligible(candidates)
        ranked = await curator(eligible, intent, top_k=top_k)
        return ranked

    results = asyncio.run(_run())

    if not results:
        console.print("[yellow]No results found.[/yellow]")
        return

    table = Table(title=f"Search: {query}")
    table.add_column("#", style="dim", width=4)
    table.add_column("Repository", style="cyan")
    table.add_column("Stars", justify="right")
    table.add_column("Language")
    table.add_column("Score", justify="right")
    table.add_column("Status")

    for i, r in enumerate(results, 1):
        status_color = "green" if r.status in ("COMPLETE", "MAINTAINED") else "red"
        table.add_row(
            str(i),
            r.full_name,
            str(r.stars),
            r.language,
            f"{r.score:.2f}",
            f"[{status_color}]{r.status}[/{status_color}]",
        )

    console.print(table)
    console.print(f"\n[dim]Found {len(results)} results from {len([r for r in results])} eligible repos[/dim]")


@app.command()
def feed(
    top_per_domain: int = typer.Option(5, "--top", "-k", help="Repos per domain"),
):
    """Generate daily feed of underrated repos grouped by domain."""
    init_db()
    from necromancer.db.session import get_session
    from necromancer.db.models import Repo, Domain, RepoStatus
    from necromancer.clustering.cluster import build_domains, store_domains
    from necromancer.embeddings.pipeline import EmbeddingPipeline
    import numpy as np

    # Check if domains exist
    with get_session() as session:
        domain_count = session.query(Domain).count()
        classified = session.query(Repo).filter(
            Repo.status.in_([RepoStatus.COMPLETE, RepoStatus.MAINTAINED]),
            Repo.embedding_id.isnot(None),
        ).count()

    if domain_count == 0:
        console.print("[yellow]No domains found. Building clusters...[/yellow]")
        pipeline = EmbeddingPipeline()
        with get_session() as session:
            repos = session.query(Repo).filter(
                Repo.status.in_([RepoStatus.COMPLETE, RepoStatus.MAINTAINED]),
                Repo.embedding_id.isnot(None),
            ).all()
            repo_data = [(r.github_id, r.embedding_id) for r in repos]

        if len(repo_data) < 50:
            console.print(f"[red]Only {len(repo_data)} eligible repos with embeddings. Need 50+ for clustering.[/red]")
            return

        # Get embeddings from ChromaDB
        import chromadb
        from chromadb.config import Settings as ChromaSettings
        chroma = chromadb.PersistentClient(
            path=str(settings.chroma_path),
            settings=ChromaSettings(anonymized_telemetry=False),
        )
        coll = chroma.get_collection(settings.chroma_collection)
        all_ids = [str(rid) for rid, _ in repo_data]
        result = coll.get(ids=all_ids, include=["embeddings"])
        embeddings = {id_: emb for id_, emb in zip(result["ids"], result["embeddings"])}

        pairs = []
        for repo_id, emb_id in repo_data:
            if emb_id in embeddings:
                pairs.append((repo_id, embeddings[emb_id]))

        clusters = build_domains(pairs)
        # Name clusters by most common word in their repos' descriptions
        domain_names = {}
        with get_session() as session:
            for cluster_id, repo_ids in clusters.items():
                repos = session.query(Repo).filter(Repo.github_id.in_(repo_ids)).all()
                words = {}
                for r in repos:
                    if r.description:
                        for w in r.description.lower().split():
                            if len(w) > 3:
                                words[w] = words.get(w, 0) + 1
                if words:
                    top_word = max(words, key=words.get)
                    domain_names[cluster_id] = top_word.title()
                else:
                    domain_names[cluster_id] = f"Domain {cluster_id}"

        store_domains(clusters, domain_names)
        console.print(f"[green]Created {len(clusters)} domains[/green]")
        domain_count = len(clusters)

    # Generate feed
    with get_session() as session:
        domains = session.query(Domain).order_by(Domain.repo_count.desc()).limit(10).all()

        table = Table(title="Daily Feed — Underrated Repos")
        table.add_column("Domain", style="bold blue")
        table.add_column("Repository", style="cyan")
        table.add_column("Stars", justify="right")
        table.add_column("Language")
        table.add_column("Description", max_width=50)

        for domain in domains:
            repos = session.query(Repo).filter(
                Repo.domain_id == domain.id,
                Repo.status.in_([RepoStatus.COMPLETE, RepoStatus.MAINTAINED]),
            ).order_by(Repo.stars.asc()).limit(top_per_domain).all()

            for i, r in enumerate(repos):
                desc = (r.description or "")[:40].encode("ascii", errors="replace").decode()
                table.add_row(
                    domain.name if i == 0 else "",
                    r.full_name,
                    str(r.stars),
                    r.language or "",
                    desc,
                )
            if repos:
                table.add_row("", "", "", "", "")  # separator

    console.print(table)
    console.print(f"\n[dim]{domain_count} domains, {classified} eligible repos[/dim]")


@app.command()
def status():
    """Show corpus status."""
    init_db()
    from necromancer.db.session import get_session
    from necromancer.db.models import Repo, Domain, RepoStatus
    from sqlalchemy import func

    with get_session() as session:
        total = session.query(Repo).count()
        by_status = session.query(Repo.status, func.count()).group_by(Repo.status).all()
        by_lang = session.query(Repo.language, func.count()).group_by(Repo.language).all()
        embedded = session.query(Repo).filter(Repo.embedding_id.isnot(None)).count()
        domains = session.query(Domain).count()

    console.print(f"[bold]Corpus Status[/bold]")
    console.print(f"  Total repos: {total}")
    console.print(f"  Embedded: {embedded}")
    console.print(f"  Domains: {domains}")
    for s, c in sorted(by_status, key=lambda x: -x[1]):
        color = "green" if s in ("COMPLETE", "MAINTAINED") else "red" if s in ("ABANDONED", "DEAD") else "yellow"
        console.print(f"  [{color}]{s}: {c}[/{color}]")
    console.print()
    for l, c in sorted(by_lang, key=lambda x: -x[1]):
        console.print(f"  {l}: {c}")


if __name__ == "__main__":
    app()
