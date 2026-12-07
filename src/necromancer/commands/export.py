"""Commands: export site (static data files) and daily (score, pick, export)."""
from pathlib import Path

import typer

from necromancer.config import settings


def _print_sizes(sizes: dict[str, int]) -> None:
    for path, n in sizes.items():
        typer.echo(f"  {path}  {n / 1024:,.1f} KB")


def site(out: Path = typer.Option(None, "--out", help="Site folder to write into (default: the FRONTEND folder).")) -> None:
    """Write data/repos.js, data/pool.js, feed.xml and sitemap.xml from the database."""
    from necromancer.db.session import get_session, init_db
    from necromancer.export.site import write_site

    init_db()
    with get_session() as session:
        sizes = write_site(session, out)
    typer.echo("Wrote:")
    _print_sizes(sizes)


def daily(out: Path = typer.Option(None, "--out", help="Site folder to write into (default: the FRONTEND folder).")) -> None:
    """Score every repo, pick today and the days ahead, then export the site. Safe to run from a scheduler."""
    from necromancer.db.session import get_session, init_db
    from necromancer.export.site import write_site
    from necromancer.ranking.service import rescore
    from necromancer.resurfacing.picks import build_range, utc_today

    init_db()
    today = utc_today()
    with get_session() as session:
        scored = rescore(session)
        typer.echo(f"Scored {scored['scored']:,} of {scored['repos']:,} repos.")
        report = build_range(session, today, settings.feed_schedule_days + 1)
        built = sum(1 for _, _, b in report if b)
        short = [(d, n) for d, n, _ in report if n < settings.feed_picks_per_day]
        typer.echo(f"Picks: {len(report)} days from {today.isoformat()}, {built} newly built.")
        for d, n in short:
            typer.echo(f"  short day {d.isoformat()}: {n} picks")
        sizes = write_site(session, out, today)
    typer.echo("Wrote:")
    _print_sizes(sizes)


def register(app: typer.Typer) -> None:
    export_app = typer.Typer(help="Export the static site's data.", no_args_is_help=True)
    export_app.command("site")(site)
    app.add_typer(export_app, name="export")
    app.command("daily")(daily)
