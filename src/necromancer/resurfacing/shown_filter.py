"""Already-shown / recycle filter (Section 8)."""
from datetime import datetime, timezone, timedelta
from loguru import logger

from necromancer.config import settings
from necromancer.db.session import get_session
from necromancer.db.models import ShownLog, Repo, RepoStatus


def get_unshown_pool(repo_ids: list[int], recycle_days: int = None) -> list[int]:
    """Filter repo_ids to only those not shown within recycle window.

    Section 8: if this list is short/empty, SHOW FEWER REPOS THAT DAY.
    Do not pad with already-shown repos to hit a target count.
    """
    if recycle_days is None:
        recycle_days = settings.recycle_after_days

    cutoff = datetime.now(timezone.utc) - timedelta(days=recycle_days)
    unshown = []

    with get_session() as session:
        for repo_id in repo_ids:
            last_shown = (
                session.query(ShownLog.shown_date)
                .filter(ShownLog.repo_id == repo_id)
                .order_by(ShownLog.shown_date.desc())
                .first()
            )
            if last_shown is None or last_shown[0] < cutoff:
                unshown.append(repo_id)

    return unshown


def record_shown(repo_ids: list[int], domain_id: int) -> None:
    """Record that repos were shown today."""
    today = datetime.now(timezone.utc).date()
    with get_session() as session:
        for repo_id in repo_ids:
            log = ShownLog(
                repo_id=repo_id,
                domain_id=domain_id,
                shown_date=today,
                recycle_after_days=settings.recycle_after_days,
            )
            session.add(log)
