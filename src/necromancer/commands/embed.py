"""necromancer embed: turn repo text into vectors for search and domains."""
from __future__ import annotations

import typer
from rich.console import Console

console = Console()


def embed(
    force: bool = typer.Option(False, "--force", help="Re-embed every repo, not just the ones that need it."),
    limit: int | None = typer.Option(None, "--limit", "-n", help="Embed at most this many repos this run."),
    batch_size: int | None = typer.Option(None, "--batch", help="Repos per batch."),
) -> None:
    """Embed repos that have no vector, an outdated one, or changed text. Safe to stop and re-run."""
    from necromancer.db.session import init_db
    from necromancer.embeddings.pipeline import embed_corpus
    from necromancer.search.fts import sync_fts

    init_db()

    def progress(done: int, total: int) -> None:
        if done == total or done % 512 < (batch_size or 64):
            console.print(f"  embedded {done}/{total}")

    stats = embed_corpus(force=force, limit=limit, batch_size=batch_size, on_batch=progress)
    why = ", ".join(f"{k}: {v}" for k, v in sorted(stats.reasons.items())) or "nothing to do"
    console.print(
        f"[green]Embedded {stats.embedded} of {stats.needed} needed[/green] ({why}). "
        f"{stats.total_rows} repos in the database; removed {stats.orphans_removed} orphan vectors, "
        f"unlinked {stats.links_cleared} rows, refreshed metadata on {stats.metadata_updated}."
    )
    indexed = sync_fts()
    console.print(f"Keyword index: {indexed} rows refreshed.")


def register(app: typer.Typer) -> None:
    app.command("embed")(embed)
