"""The numbers a person needs about the corpus, counted from the database.

``necromancer status`` prints them and ``--write`` saves them as docs/STATE.md,
so nobody types a number by hand again.
"""
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from necromancer.config import settings
from necromancer.db.models import DailyFeed, Domain, Repo, RepoStatus, ShownLog
from necromancer.export.shape import eligible_filter, slug_for_domain


def _count(session: Session, *where) -> int:
    return session.scalar(select(func.count()).select_from(Repo).where(*where)) or 0


def _grouped(session: Session, column, *where) -> list[tuple[str, int]]:
    rows = session.execute(select(column, func.count()).where(*where).group_by(column)).all()
    out = [((k.value if isinstance(k, RepoStatus) else ("(none)" if k is None else str(k))), n) for k, n in rows]
    return sorted(out, key=lambda x: (-x[1], x[0]))


def push_strata(session: Session, today: date) -> list[tuple[str, int]]:
    """Repos per last-push stratum (as configured in sample_push_strata), counted from pushed_at."""
    now = datetime.combine(today, datetime.min.time())
    out = []
    for name, newest, oldest in settings.push_strata_list:
        # The newest stratum has no upper edge: a push made today, after midnight, is still fresh.
        where = [Repo.pushed_at <= now - timedelta(days=newest)] if newest > 0 else [Repo.pushed_at.is_not(None)]
        if oldest is not None:
            where.append(Repo.pushed_at > now - timedelta(days=oldest))
        out.append((f"{name} ({newest} to {oldest if oldest is not None else '…'} days)", _count(session, *where)))
    out.append(("no push date", _count(session, Repo.pushed_at.is_(None))))
    return out


def collect(session: Session, today: date | None = None) -> dict:
    today = today or datetime.now(timezone.utc).replace(tzinfo=None).date()
    midnight = datetime.combine(today, datetime.min.time())
    total = _count(session)
    eligible_ids = set(session.scalars(select(Repo.id).where(*eligible_filter())))

    domains = session.scalars(select(Domain)).all()
    elig_by_domain = dict(session.execute(
        select(Repo.domain_id, func.count()).where(*eligible_filter(), Repo.domain_id.is_not(None)).group_by(Repo.domain_id)
    ).all())
    domain_rows = sorted(
        ((d.name, slug_for_domain(d), elig_by_domain.get(d.id, 0)) for d in domains), key=lambda x: (-x[2], x[0] or "")
    )

    days = [r.date() if isinstance(r, datetime) else datetime.fromisoformat(str(r)).date()
            for r in session.scalars(select(DailyFeed.date).distinct())]
    window = settings.recycle_after_days
    blocked = set(session.scalars(
        select(ShownLog.repo_id).where(ShownLog.shown_date > midnight - timedelta(days=window))
    ))
    left = len(eligible_ids - blocked)
    per_day = max(1, settings.feed_picks_per_day)

    return {
        "today": today.isoformat(),
        "repos": total,
        "eligible": len(eligible_ids),
        "by_status": _grouped(session, Repo.status),
        "by_language": _grouped(session, Repo.language),
        "by_push": push_strata(session, today),
        "by_sample_stratum": _grouped(session, Repo.sample_stratum, Repo.sample_stratum.is_not(None)),
        "by_source": _grouped(session, Repo.source),
        "by_classifier": _grouped(session, Repo.classified_by),
        "filled": [
            ("README", _count(session, Repo.readme.is_not(None))),
            ("file tree", _count(session, Repo.file_tree.is_not(None))),
            ("dependencies", _count(session, Repo.deps.is_not(None))),
            ("evidence (issues, releases, commits)", _count(session, Repo.evidence_fetched_at.is_not(None))),
            ("LLM summary", _count(session, Repo.summary.is_not(None))),
            ("embedded", _count(session, Repo.embedding_id.is_not(None))),
            ("craft score", _count(session, Repo.quality_score.is_not(None))),
            ("in a domain", _count(session, Repo.domain_id.is_not(None))),
        ],
        "domains": len(domains),
        "domains_with_eligible": sum(1 for _, _, n in domain_rows if n),
        "eligible_without_domain": _count(session, *eligible_filter(), Repo.domain_id.is_(None)),
        "top_domains": domain_rows[:15],
        "days_picked": sum(1 for d in days if d <= today),
        "days_ahead": sum(1 for d in days if d > today),
        "newest_pick_day": max(days).isoformat() if days else None,
        "pick_rows": session.scalar(select(func.count()).select_from(DailyFeed)) or 0,
        "pool_left": left,
        "pool_days_left": left // per_day,
        "recycle_days": window,
    }


def _pct(n: int, total: int) -> str:
    return f"{100 * n / total:.1f}%" if total else "-"


def render_text(s: dict) -> str:
    """Plain-text report for the terminal."""
    t = s["repos"]
    lines = [f"Necromancer status, {s['today']} (UTC)", "",
             f"Repos: {t:,}   eligible: {s['eligible']:,}", ""]

    def block(title, rows, total=t):
        lines.append(title)
        for name, n in rows:
            lines.append(f"  {name:<40} {n:>7,}  {_pct(n, total):>6}")
        lines.append("")

    block("By status", s["by_status"])
    block("By language", s["by_language"])
    block("By last push", s["by_push"])
    if s["by_sample_stratum"]:
        block("By sampling cell", s["by_sample_stratum"])
    block("By source", s["by_source"])
    block("Classified by", s["by_classifier"])
    block("Filled in", s["filled"])
    lines.append(f"Domains: {s['domains']} ({s['domains_with_eligible']} with eligible repos); "
                 f"eligible repos with no domain: {s['eligible_without_domain']:,}")
    for name, slug, n in s["top_domains"][:10]:
        lines.append(f"  {name or '(no name)'} [{slug}]  {n:,} eligible")
    lines.append("")
    lines.append(f"Daily picks: days shown so far {s['days_picked']}, days scheduled ahead {s['days_ahead']}, "
                 f"picks in all {s['pick_rows']}, newest day {s['newest_pick_day'] or '-'}")
    lines.append(f"Pool left before repeats: {s['pool_left']:,} eligible repos not shown in the last "
                 f"{s['recycle_days']} days (about {s['pool_days_left']} days of picks)")
    return "\n".join(lines)


def render_markdown(s: dict, generated: str | None = None) -> str:
    """docs/STATE.md: the same numbers as tables."""
    generated = generated or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    t = s["repos"]
    out = ["# Necromancer state", "",
           f"Generated by `necromancer status --write` on {generated}, counted from the database. "
           "Do not edit by hand: run the command again.", "",
           f"- Repos: **{t:,}**", f"- Eligible (Alive or Finished, not archived): **{s['eligible']:,}**",
           f"- Domains: {s['domains']} ({s['domains_with_eligible']} with eligible repos); "
           f"eligible repos with no domain: {s['eligible_without_domain']:,}",
           f"- Daily picks: days shown so far {s['days_picked']}, days scheduled ahead {s['days_ahead']}, "
           f"picks in all {s['pick_rows']} (newest day {s['newest_pick_day'] or 'none yet'})",
           f"- Pool left before repeats: {s['pool_left']:,} eligible repos not shown in the last "
           f"{s['recycle_days']} days, about {s['pool_days_left']} days of picks", ""]

    def table(title, rows, total=t):
        out.extend([f"## {title}", "", "| | Count | Share |", "|---|---:|---:|"])
        out.extend(f"| {name} | {n:,} | {_pct(n, total)} |" for name, n in rows)
        out.append("")

    table("By status", s["by_status"])
    table("By language", s["by_language"])
    table("By last push", s["by_push"])
    if s["by_sample_stratum"]:
        table("By sampling cell", s["by_sample_stratum"])
    table("By source", s["by_source"])
    table("Classified by", s["by_classifier"])
    table("Filled in", s["filled"])
    if s["top_domains"]:
        out.extend(["## Largest domains", "", "| Domain | Slug | Eligible repos |", "|---|---|---:|"])
        out.extend(f"| {name or '(no name)'} | {slug} | {n:,} |" for name, slug, n in s["top_domains"])
        out.append("")
    return "\n".join(out)
