"""Old entry point, kept so existing notes still work. Same as ``necromancer embed``."""
import typer

from necromancer.commands.embed import embed

app = typer.Typer(add_completion=False)
app.command()(embed)

if __name__ == "__main__":
    app()
