"""Necromancer command line.

Each group of commands lives in its own module under ``necromancer.commands``
and adds itself with ``register(app)``. Run ``necromancer --help`` for the list.
"""
import importlib
import io
import sys

import typer

# Windows consoles choke on non-ASCII output unless told otherwise.
if sys.platform == "win32" and hasattr(sys.stdout, "buffer") and not getattr(sys.stdout, "_necro_wrapped", False):
    try:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")
        sys.stdout._necro_wrapped = True  # type: ignore[attr-defined]
    except (AttributeError, ValueError):
        pass

app = typer.Typer(
    help="Necromancer: finds good GitHub projects that nobody is looking at.",
    no_args_is_help=True,
    add_completion=False,
)

#: Command modules, in the order they appear in --help.
COMMAND_MODULES = (
    "corpus",      # fetch, refresh
    "classify",    # classify
    "embed",       # embed
    "domains",     # domains build / list
    "search",      # search
    "feed",        # feed build / show
    "export",      # export site, daily
    "status",      # status
    "serve",       # serve (the API and the site)
    "benchmark",   # benchmark draw / run
)


def _load_commands() -> None:
    for name in COMMAND_MODULES:
        module_name = f"necromancer.commands.{name}"
        try:
            module = importlib.import_module(module_name)
        except ModuleNotFoundError as exc:
            if exc.name == module_name:
                continue  # that group is not built yet
            raise
        module.register(app)


_load_commands()


def main() -> None:
    app()


if __name__ == "__main__":
    main()
