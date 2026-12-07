"""`necromancer benchmark ...`: draw the set, label it, import the labels, score the Archivist.

The owner's labels are the ground truth. Nothing here labels a repo, suggests a
label or orders repos by a guess.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import typer
from rich.console import Console

from necromancer.scripts import archivist_benchmark as harness
from necromancer.scripts import draw_benchmark_set as drawing

console = Console()
bench = typer.Typer(help="Benchmark the Archivist against the owner's hand labels.", no_args_is_help=True)


def _init_db() -> None:
    from necromancer.db.session import init_db

    init_db()


def _github():
    """Kept as a function so tests can swap in a fake GitHub."""
    return drawing.GitHubAccess.from_settings()


async def _token_check() -> tuple[bool, str]:
    try:
        gh = _github()
    except drawing.GitHubStop as exc:
        return False, str(exc)
    try:
        left = await gh.check_token()
        return True, f"GitHub token works (search {left.get('search')}, GraphQL {left.get('graphql')} left this hour)"
    except drawing.GitHubStop as exc:
        return False, str(exc)
    except Exception as exc:
        return False, f"could not reach GitHub: {type(exc).__name__}: {exc}"
    finally:
        await gh.close()


def _print_draw_summary(draw: dict) -> None:
    s = drawing.draw_summary(draw)
    console.print(f"Draw: {s['rows']} of {s['planned']} rows drawn, {s['empty_slots']} slots still empty.")
    for key, d in s["new_by_stratum"].items():
        console.print(f"  new {key:14} {d['filled']:>3} / {d['planned']}")
    g = s["github"]
    console.print(f"  GitHub so far: {g.get('searches', 0)} searches, {g.get('graphql_points', 0)} GraphQL points")


@bench.command("draw")
def draw_cmd(
    seed: int = typer.Option(drawing.SEED, help="Seed for the 140 new slots. Keep the default to resume."),
    form_only: bool = typer.Option(False, "--form-only", help="Only rebuild the labelling form from the draw file."),
    no_github: bool = typer.Option(False, "--no-github", help="Fill only what needs no GitHub (the jar rows)."),
    stale_limit: int = typer.Option(0, help="Fill at most this many stale slots this run (0 = all)."),
):
    """Grow the draw to 200 (resumable: only empty slots are filled) and rebuild the form."""
    _init_db()
    try:
        draw = drawing.load_or_create(drawing.BASE_PATH, drawing.DRAW_PATH, seed)
    except (ValueError, FileNotFoundError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1)

    if not form_only:
        n = drawing.fill_jar(draw)
        console.print(f"Jar: filled {n} slots from the corpus database.")
        drawing.save_draw(draw)
        stale_empty = drawing.empty_slots(draw, "stale")
        if stale_empty and no_github:
            console.print(f"Stale: {len(stale_empty)} slots left empty (--no-github).")
        elif stale_empty:
            ok, msg = asyncio.run(_token_check())
            if not ok:
                console.print(f"[red]Stale: {len(stale_empty)} slots left empty. {msg}[/red]")
            else:
                console.print(msg)
                filled, stop = asyncio.run(_fill_stale(draw, stale_limit or None))
                console.print(f"Stale: filled {filled} slots.")
                if stop:
                    console.print(f"[yellow]Stopped early: {stop}[/yellow]")
        drawing.save_draw(draw)

    path = drawing.write_form(draw)
    _print_draw_summary(draw)
    console.print(f"Draw file: {drawing.DRAW_PATH}")
    console.print(f"Form: {path} (labels already saved in the browser are kept)")
    left = len(drawing.empty_slots(draw))
    if left:
        console.print(f"[yellow]{left} slots are still empty. Run `necromancer benchmark draw` again "
                      "once GitHub accepts the token in .env; filled rows will not change.[/yellow]")


async def _fill_stale(draw: dict, limit: int | None):
    gh = _github()
    try:
        return await drawing.fill_stale(draw, gh, save=drawing.save_draw, limit=limit)
    finally:
        await gh.close()


@bench.command("status")
def status_cmd(
    offline: bool = typer.Option(False, "--offline", help="Do not ask GitHub whether the token works."),
):
    """How many of the drawn repos are labelled, per stratum, and whether the set is ready."""
    _init_db()
    try:
        draw = harness.load_draw(drawing.DRAW_PATH)
    except harness.BenchmarkError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1)
    labels = harness.load_labels(harness.LABELS_PATH)
    st = harness.label_status(draw, labels)
    console.print(f"Drawn: {st['drawn']} of {st['planned']}  (empty slots: {st['empty_slots']})")
    if labels is None:
        console.print("Labels: none imported yet (labels made in the form live in the browser until you "
                      "export and run `necromancer benchmark import-labels`).")
    else:
        console.print(f"Labelled: {st['labelled']} of {st['drawn']}, {st['ineligible']} INELIGIBLE, "
                      f"{st['skipped']} skipped (imported {st['labels_imported_at']})")
    console.print(f"  {'stratum':16}{'drawn':>6}{'labelled':>10}{'inelig.':>9}")
    for g, d in st["by_group"].items():
        console.print(f"  {g:16}{d['rows']:>6}{d['labelled']:>10}{d['ineligible']:>9}")
    if st["unknown_labels"]:
        console.print(f"[yellow]{len(st['unknown_labels'])} labels are for repos not in the draw.[/yellow]")
    if st["empty_slots"] and not offline:
        ok, msg = asyncio.run(_token_check())
        console.print(msg if ok else f"[red]{msg}[/red]")
    if st["ready"]:
        console.print("[green]Ready: every drawn repo is labelled and the set is complete.[/green]")
    else:
        console.print("Not ready: " + "; ".join(st["not_ready_because"]) + ".")


@bench.command("import-labels")
def import_labels_cmd(
    export_file: Path = typer.Argument(..., exists=True, dir_okay=False, help="The JSON file the form exported."),
    replace: bool = typer.Option(False, "--replace", help="Allow the export to change or drop labels already imported."),
):
    """Turn the form's export into tests/fixtures/benchmark_labels.json."""
    _init_db()
    try:
        draw = harness.load_draw(drawing.DRAW_PATH)
        res = harness.import_labels(export_file, draw, harness.LABELS_PATH, force=replace)
    except harness.BenchmarkError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1)
    console.print(f"Imported {res['labelled']} labels into {res['path']} "
                  f"({res['added']} new, {res['changed']} changed, {res['dropped']} dropped).")
    if res["unknown"]:
        console.print(f"[yellow]{len(res['unknown'])} labels were for repos not in the draw and were left out.[/yellow]")


@bench.command("run")
def run_cmd(
    provider: str = typer.Option(..., "--provider", help="Archivist provider, e.g. nim, groq, gemini."),
    model: str = typer.Option(None, "--model", help="Model name, if the provider takes one."),
    limit: int = typer.Option(0, "--limit", help="Score only the first N labelled repos (0 = all)."),
    timeout: float = typer.Option(300.0, help="Seconds before one call counts as a timeout."),
    pace: float = typer.Option(0.0, help="Extra seconds to wait between calls."),
    live_clock: bool = typer.Option(False, "--live-clock",
                                    help="Measure ages from today instead of from each repo's draw date."),
):
    """Run the production Archivist over the labelled set and write a results file."""
    _init_db()
    try:
        result = asyncio.run(harness.run_benchmark(
            provider, model, limit=limit or None, timeout=timeout, pace=pace,
            draw_path=drawing.DRAW_PATH, labels_path=harness.LABELS_PATH,
            out_dir=harness.OUT_DIR, freeze=not live_clock, echo=lambda s: console.print(s, markup=False, highlight=False)))
    except harness.BenchmarkError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1)
    console.print()
    console.print(harness.format_report(result), markup=False, highlight=False)


def register(app: typer.Typer) -> None:
    app.add_typer(bench, name="benchmark")
