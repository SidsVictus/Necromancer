"""Old entry point for fetching repos. The work now lives in
``necromancer fetch`` (see ``necromancer.commands.corpus``); this keeps
``python -m necromancer.scripts.fetch_repos`` working for old notes and shells.
"""
import typer

from necromancer.commands.corpus import fetch
from necromancer.github.store import parse_github_dt  # noqa: F401  (kept for old imports)

app = typer.Typer(add_completion=False)
app.command()(fetch)

if __name__ == "__main__":
    app()
