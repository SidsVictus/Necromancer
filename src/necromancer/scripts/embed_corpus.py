import typer
from rich.console import Console

from necromancer.db.session import init_db
from necromancer.embeddings.pipeline import EmbeddingPipeline

app = typer.Typer()
console = Console()


@app.command()
def main(
    batch_size: int = typer.Option(32, "--batch", "-b"),
):
    init_db()
    console.print("[green]Starting embedding pipeline...[/green]")

    pipeline = EmbeddingPipeline()
    pipeline.run_full_corpus(batch_size=batch_size)

    console.print("[green]Embedding complete![/green]")


if __name__ == "__main__":
    app()