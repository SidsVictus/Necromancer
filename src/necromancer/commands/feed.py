"""Commands: score (craft score) and feed build / show / clear (daily picks)."""
from datetime import date

import typer

from necromancer.config import settings


def _day(value: str | None) -> date:
    from necromancer.resurfacing.picks import utc_today

    if not value:
        return utc_today()
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise typer.BadParameter(f"not a date: {value!r} (use YYYY-MM-DD)") from None


def score(limit: int = typer.Option(None, "--limit", help="Only the first N repos (by id); default all.")) -> None:
    """Recompute the craft score (how well made a repo looks, no stars) for every repo."""
    from necromancer.db.session import get_session, init_db
    from necromancer.ranking.service import rescore

    init_db()
    with get_session() as session:
        out = rescore(session, limit=limit)
    typer.echo(f"Scored {out['scored']:,} of {out['repos']:,} repos.")


def build(
    day: str = typer.Option(None, "--date", help="First day to build, YYYY-MM-DD (default today, UTC)."),
    days: int = typer.Option(1, "--days", min=1, help="Build this many days, starting at --date."),
) -> None:
    """Pick the day's projects (one lead and five more) and log them as shown.

    A day that already has picks is left as it is, so this is safe to run again.
    """
    from necromancer.db.session import get_session, init_db
    from necromancer.resurfacing.picks import build_range

    init_db()
    with get_session() as session:
        for d, n, built in build_range(session, _day(day), days):
            note = "built" if built else "already built, left alone"
            short = "" if n >= settings.feed_picks_per_day else f" (short day: only {n} qualified)"
            typer.echo(f"{d.isoformat()}  {n} picks  {note}{short}")


def show(day: str = typer.Option(None, "--date", help="Day to show, YYYY-MM-DD (default today, UTC).")) -> None:
    """Print a day's picks (or the newest earlier day's, if that day has none)."""
    from necromancer.db.session import get_session, init_db
    from necromancer.export.shape import epitaph, feed_day
    from necromancer.resurfacing.picks import picks_for

    init_db()
    with get_session() as session:
        found = feed_day(session, _day(day))
        if found is None:
            typer.echo("No picks on or before that day. Run `necromancer feed build`.")
            raise typer.Exit(1)
        typer.echo(f"Picks for {found.isoformat()}")
        for slot, repo in picks_for(session, found):
            q = "-" if repo.quality_score is None else f"{repo.quality_score:.2f}"
            typer.echo(f"  {slot:<5} {repo.full_name:<45} {repo.language or '':<11} craft {q}")
            typer.echo(f"        {epitaph(repo)}")


def clear(start: str = typer.Option(..., "--from", help="Remove picks from this day on, YYYY-MM-DD.")) -> None:
    """Remove future picks so they can be rebuilt. Today and earlier days are history and stay."""
    from necromancer.db.session import get_session, init_db
    from necromancer.resurfacing.picks import clear_from

    init_db()
    with get_session() as session:
        out = clear_from(session, _day(start))
    typer.echo(f"Removed {out['feed_rows']} picks and {out['shown_rows']} shown-log rows from "
               f"{out['from'].isoformat()} on.")


def register(app: typer.Typer) -> None:
    app.command("score")(score)
    feed_app = typer.Typer(help="Daily picks: build, show, clear.", no_args_is_help=True)
    feed_app.command("build")(build)
    feed_app.command("show")(show)
    feed_app.command("clear")(clear)
    app.add_typer(feed_app, name="feed")
