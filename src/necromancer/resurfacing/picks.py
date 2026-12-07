"""Daily picks and domain shelves.

Six a day: one lead and five more. How they are chosen:
- Only eligible repos (MAINTAINED or COMPLETE, not archived).
- Never a repo shown as a daily pick within ``recycle_after_days`` (180) of the
  day, either side, so a schedule built ahead can never repeat one too soon.
- Each candidate gets a random draw seeded by the date and weighted by its
  craft score (Efraimidis-Spirakis keys), so better-made repos come up more
  often, the same date always gives the same six, and it is not simply the
  top six of the pool. Walking down that order, we take a repo only if it adds
  a new language and a new domain, and relax that rule only when nothing fits.
- If fewer than six qualify, the day gets fewer. Never padded.
- A day that already has picks is left alone: building it again changes nothing.

Shelves (``byDomain``) are browsing lists, not picks: up to six per domain,
drawn from the domain's best by craft score, reshuffled once a week. They are
not written to the shown log.
"""
import random
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from necromancer.config import settings
from necromancer.db.models import DailyFeed, Domain, Repo, ShownLog
from necromancer.export.shape import best_first, eligible_filter, epitaph, slug_for_domain

NEUTRAL_SCORE = 0.5      # a repo not scored yet counts as average
WEIGHT_POWER = 4         # how strongly craft score tilts the draw
SHELF_DEPTH = 4          # a shelf draws from the top (size x this) of its domain


@dataclass(frozen=True)
class Candidate:
    id: int
    score: float | None
    language: str | None
    domain_id: int | None


def _midnight(day: date) -> datetime:
    return datetime.combine(day, datetime.min.time())


def utc_today() -> date:
    return datetime.now(timezone.utc).replace(tzinfo=None).date()


def _weight(score: float | None) -> float:
    s = NEUTRAL_SCORE if score is None else score
    return max(s, 0.02) ** WEIGHT_POWER


def choose(candidates: list[Candidate], day: date, n: int) -> list[Candidate]:
    """Pick up to ``n`` candidates for ``day``. Pure and deterministic: same input, same output.

    The result is ordered lead first (best craft score of the chosen), then the rest by score.
    """
    rng = random.Random(f"necromancer-picks-{day.isoformat()}")
    keyed = []
    for c in sorted(candidates, key=lambda c: c.id):
        u = rng.random() or 1e-12
        keyed.append((u ** (1.0 / _weight(c.score)), c))
    order = [c for _, c in sorted(keyed, key=lambda x: (-x[0], x[1].id))]

    chosen: list[Candidate] = []
    langs: set = set()
    domains: set = set()

    def new_lang(c):
        return c.language not in langs

    def new_domain(c):
        return c.domain_id is None or c.domain_id not in domains

    # Strictest rule first; each later rule is used only when the stricter one finds nothing.
    rules = (
        lambda c: new_lang(c) and new_domain(c),
        new_domain,
        new_lang,
        lambda c: True,
    )
    while len(chosen) < n:
        taken = {c.id for c in chosen}
        pick = None
        for rule in rules:
            pick = next((c for c in order if c.id not in taken and rule(c)), None)
            if pick:
                break
        if pick is None:
            break  # pool exhausted: show fewer, never pad
        chosen.append(pick)
        langs.add(pick.language)
        if pick.domain_id is not None:
            domains.add(pick.domain_id)

    return sorted(chosen, key=lambda c: (-(NEUTRAL_SCORE if c.score is None else c.score), c.id))


def recently_shown(session: Session, day: date, window: int | None = None) -> set[int]:
    """Repo ids shown as a daily pick within ``window`` days of ``day`` (either side, not the day itself)."""
    window = settings.recycle_after_days if window is None else window
    lo = _midnight(day - timedelta(days=window - 1))
    hi = _midnight(day + timedelta(days=window - 1))
    me = _midnight(day)
    rows = session.scalars(
        select(ShownLog.repo_id).where(ShownLog.shown_date >= lo, ShownLog.shown_date <= hi, ShownLog.shown_date != me)
    )
    return set(rows)


def candidates(session: Session, day: date) -> list[Candidate]:
    """Eligible repos not shown within the recycle window of ``day``."""
    shown = recently_shown(session, day)
    rows = session.execute(
        select(Repo.id, Repo.quality_score, Repo.language, Repo.domain_id).where(*eligible_filter())
    ).all()
    return [Candidate(*r) for r in rows if r[0] not in shown]


def picks_for(session: Session, day: date) -> list[tuple[str, Repo]]:
    """The stored picks for a day as (slot, repo), lead first."""
    rows = session.execute(
        select(DailyFeed.slot, Repo).join(Repo, Repo.id == DailyFeed.repo_id)
        .where(DailyFeed.date == _midnight(day)).order_by(DailyFeed.rank)
    ).all()
    return [(slot, repo) for slot, repo in rows]


def build_day(session: Session, day: date, n: int | None = None) -> tuple[list[tuple[str, Repo]], bool]:
    """Pick and store the day's repos. Returns (picks, built); built is False if the day already had picks."""
    existing = picks_for(session, day)
    if existing:
        return existing, False
    n = settings.feed_picks_per_day if n is None else n
    chosen = choose(candidates(session, day), day, n)
    when = _midnight(day)
    repos = {r.id: r for r in session.scalars(select(Repo).where(Repo.id.in_([c.id for c in chosen])))}
    out = []
    for rank, c in enumerate(chosen, start=1):
        repo = repos[c.id]
        slot = "lead" if rank == 1 else "pick"
        session.add(DailyFeed(
            date=when, domain_id=repo.domain_id, repo_id=repo.id, rank=rank, slot=slot,
            stars_at_feature=repo.stars, blurb=epitaph(repo) or None,
        ))
        session.add(ShownLog(
            repo_id=repo.id, domain_id=repo.domain_id, shown_date=when,
            recycle_after_days=settings.recycle_after_days,
        ))
        out.append((slot, repo))
    session.commit()
    return out, True


def build_range(session: Session, start: date, days: int = 1) -> list[tuple[date, int, bool]]:
    """Build ``days`` days from ``start``, in date order. Returns (day, count, built) per day."""
    report = []
    for i in range(max(1, days)):
        day = start + timedelta(days=i)
        picks, built = build_day(session, day)
        report.append((day, len(picks), built))
    return report


def clear_from(session: Session, start: date, today: date | None = None) -> dict:
    """Remove picks from ``start`` on, but only future days: today and earlier are history."""
    today = today or utc_today()
    first = max(start, today + timedelta(days=1))
    when = _midnight(first)
    feed = session.execute(delete(DailyFeed).where(DailyFeed.date >= when)).rowcount
    shown = session.execute(delete(ShownLog).where(ShownLog.shown_date >= when)).rowcount
    session.commit()
    return {"from": first, "feed_rows": feed or 0, "shown_rows": shown or 0}


def picked_days(session: Session) -> list[date]:
    rows = session.scalars(select(DailyFeed.date).distinct().order_by(DailyFeed.date))
    return [r.date() if isinstance(r, datetime) else datetime.fromisoformat(str(r)).date() for r in rows]


def shelves(session: Session, day: date, size: int | None = None) -> dict[str, list[Repo]]:
    """Up to ``size`` eligible repos per domain, best-made first, reshuffled each ISO week."""
    size = settings.feed_shelf_size if size is None else size
    year, week, _ = day.isocalendar()
    out: dict[str, list[Repo]] = {}
    for d in session.scalars(select(Domain).order_by(Domain.id)):
        slug = slug_for_domain(d)
        if not slug or slug in out:
            continue
        pool = session.scalars(
            select(Repo).where(*eligible_filter(), Repo.domain_id == d.id)
            .order_by(*best_first()).limit(size * SHELF_DEPTH)
        ).all()
        if not pool:
            continue
        rng = random.Random(f"necromancer-shelf-{slug}-{year}-W{week:02d}")
        picked = rng.sample(pool, min(size, len(pool)))
        picked.sort(key=lambda r: (-(NEUTRAL_SCORE if r.quality_score is None else r.quality_score), r.id))
        out[slug] = picked
    return out
