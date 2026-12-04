"""Shown log: which repos were shown as daily picks, and when they may return.

The daily picks in ``resurfacing.picks`` use the same rule; these two helpers
are kept for callers that work with plain id lists. Dates are naive UTC, as
everywhere in the database (comparing with an aware datetime used to fail).
"""
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select

from necromancer.config import settings
from necromancer.db.models import ShownLog
from necromancer.db.session import get_session


def _today() -> date:
    return datetime.now(timezone.utc).replace(tzinfo=None).date()


def get_unshown_pool(repo_ids: list[int], recycle_days: int | None = None, day: date | None = None) -> list[int]:
    """The ids from ``repo_ids`` not shown in the ``recycle_days`` before ``day`` (default today).

    If this list is short, show fewer repos that day; never pad with repeats.
    """
    recycle_days = settings.recycle_after_days if recycle_days is None else recycle_days
    day = day or _today()
    cutoff = datetime.combine(day - timedelta(days=recycle_days), datetime.min.time())
    if not repo_ids:
        return []
    with get_session() as session:
        recent = set(session.scalars(
            select(ShownLog.repo_id).where(ShownLog.repo_id.in_(repo_ids), ShownLog.shown_date > cutoff)
        ))
    return [r for r in repo_ids if r not in recent]


def record_shown(repo_ids: list[int], domain_id: int | None, day: date | None = None) -> None:
    """Log that the repos were shown on ``day`` (default today). Logging the same day twice is a no-op."""
    when = datetime.combine(day or _today(), datetime.min.time())
    with get_session() as session:
        already = set(session.scalars(
            select(ShownLog.repo_id).where(ShownLog.repo_id.in_(repo_ids), ShownLog.shown_date == when)
        ))
        for repo_id in repo_ids:
            if repo_id in already:
                continue
            session.add(ShownLog(
                repo_id=repo_id, domain_id=domain_id, shown_date=when,
                recycle_after_days=settings.recycle_after_days,
            ))
