"""Command: status (the corpus in numbers; --write saves docs/STATE.md)."""
from pathlib import Path

import typer


def status(
    write: bool = typer.Option(False, "--write", help="Also write the numbers to docs/STATE.md."),
    path: Path = typer.Option(None, "--path", help="Where --write saves (default docs/STATE.md)."),
) -> None:
    """Print the numbers a person needs: repos, statuses, languages, evidence, domains, picks."""
    from necromancer.db.session import PROJECT_ROOT, get_session, init_db
    from necromancer.export.state import collect, render_markdown, render_text

    init_db()
    with get_session() as session:
        stats = collect(session)
    typer.echo(render_text(stats))
    if write or path:
        target = Path(path or PROJECT_ROOT / "docs" / "STATE.md")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(render_markdown(stats) + "\n", encoding="utf-8", newline="\n")
        typer.echo(f"\nWrote {target}")


def register(app: typer.Typer) -> None:
    app.command("status")(status)
