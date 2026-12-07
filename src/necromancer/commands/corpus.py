"""Corpus commands: ``fetch`` (stratified sampling of new repos) and
``refresh`` (backfill evidence for rows already stored).

Both are safe to stop and run again: ``fetch`` tops up each cell to
``--per-cell`` and skips full cells; ``refresh`` skips rows that already have
evidence unless told ``--all``. Each batch is committed on its own, so other
processes reading the database never wait long.
"""
import asyncio
import math
import random
import re
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Callable

import typer
from rich.console import Console
from sqlalchemy import func, select

from necromancer.config import settings
from necromancer.db.models import Repo, RepoStatus
from necromancer.db.session import get_session, init_db
from necromancer.github.client import GitHubClient, RateLimitError, TokenRejectedError
from necromancer.github.graphql_client import GraphQLClient
from necromancer.github.sampler import Cell, build_cells, sample_cell
from necromancer.github.store import apply_fetched, new_repo, utcnow
from necromancer.agents.archivist import nothing_to_read_result
from necromancer.utils.repo_kind import KindFinding, find_kind_for, too_little_to_judge

console = Console()

SessionFactory = Callable[[], AbstractContextManager]

#: Repos aliased into one GraphQL query. By GitHub's published cost formula a
#: block of ten repos needs about 100 connection requests, which is 1 point;
#: the commands print the real cost so this can be checked on the first run.
DEFAULT_BATCH = 10


@dataclass
class GqlStats:
    queries: int = 0
    points: int = 0
    first_cost: int | None = None
    first_batch: int | None = None
    remaining: int | None = None

    def note(self, gql: GraphQLClient, batch_len: int, calls_before: int, points_before: int) -> None:
        self.queries += gql.calls - calls_before
        self.points += gql.total_cost - points_before
        if self.first_cost is None and gql.last_cost is not None:
            self.first_cost, self.first_batch = gql.last_cost, batch_len
        self.remaining = gql.remaining

    def line(self, repos: int) -> str:
        per_query = f"{self.points / self.queries:.2f}" if self.queries else "-"
        first = (f"; first query cost {self.first_cost} point(s) for {self.first_batch} repos"
                 if self.first_cost is not None else "")
        return (f"GraphQL: {self.queries} queries, {self.points} points measured by rateLimit.cost "
                f"({per_query} per query, {repos} repos){first}; {self.remaining} points left this hour")


async def _fetch_batch(gql: GraphQLClient, targets: list[tuple[str, str, str | None]], stats: GqlStats):
    calls, points = gql.calls, gql.total_cost
    results = await gql.fetch_many(targets)
    stats.note(gql, len(targets), calls, points)
    return results


def _split(full_name: str) -> tuple[str, str]:
    owner, _, name = full_name.partition("/")
    return owner, name


# --------------------------------------------------------------------- fetch

@dataclass
class FetchStats:
    added: dict[str, int] = field(default_factory=dict)   # by stratum name
    cells_done: int = 0
    cells_skipped: int = 0
    searches: int = 0
    gone: int = 0
    gql: GqlStats = field(default_factory=GqlStats)


async def run_fetch(cells: list[Cell], per_cell: int, *, rest: GitHubClient, gql: GraphQLClient,
                    rng: random.Random, today: date, batch_size: int = DEFAULT_BATCH,
                    session_factory: SessionFactory = get_session, out: Console = console) -> FetchStats:
    stats = FetchStats()
    with session_factory() as s:
        known: set[int] = set(s.scalars(select(Repo.github_id)).all())

    async def search(query: str, page: int) -> dict:
        return await rest.search_repos(query, per_page=100, page=page)

    for n, cell in enumerate(cells, 1):
        with session_factory() as s:
            have = s.scalar(select(func.count()).select_from(Repo).where(Repo.sample_stratum == cell.label)) or 0
        need = per_cell - have
        if need <= 0:
            stats.cells_skipped += 1
            continue

        draw = await sample_cell(search, cell, need, rng, today, exclude=known)
        stats.searches += draw.searches
        added = 0
        queue = list(draw.candidates)
        while queue and added < need:
            take = min(batch_size, need - added + 2)
            batch, queue = queue[:take], queue[take:]
            targets = [(*_split(it["full_name"]), cell.language) for it in batch]
            results = await _fetch_batch(gql, targets, stats.gql)
            now = utcnow()
            with session_factory() as s:
                for item, data in zip(batch, results):
                    if added >= need:
                        break
                    if data is None:
                        stats.gone += 1
                        continue
                    gid = data.get("github_id")
                    if gid != item["id"] or gid in known or data.get("is_fork") or data.get("archived"):
                        continue
                    s.add(new_repo(data, stratum=cell.label, now=now))
                    known.add(gid)
                    added += 1
        stats.added[cell.stratum] = stats.added.get(cell.stratum, 0) + added
        stats.cells_done += 1
        out.print(f"[{n}/{len(cells)}] {cell.label}: +{added} (now {have + added}/{per_cell}, "
                  f"cell holds {draw.total:,}) searches={stats.searches} points={stats.gql.points} "
                  f"left={stats.gql.remaining}")
    return stats


def _plan(cells: list[Cell], per_cell: int, batch_size: int,
          session_factory: SessionFactory = get_session) -> tuple[int, int, int]:
    """(cells still short, repos wanted, estimated GraphQL points). No network."""
    short = wanted = 0
    with session_factory() as s:
        rows = dict(s.execute(
            select(Repo.sample_stratum, func.count()).where(Repo.sample_stratum.is_not(None))
            .group_by(Repo.sample_stratum)).all())
    for cell in cells:
        need = per_cell - rows.get(cell.label, 0)
        if need > 0:
            short += 1
            wanted += need
    points = sum(math.ceil(max(per_cell - rows.get(c.label, 0), 0) / batch_size) for c in cells)
    return short, wanted, points


def _languages_in_db(session_factory: SessionFactory = get_session) -> list[str]:
    with session_factory() as s:
        return [lang for lang, in s.execute(
            select(Repo.language).where(Repo.language.is_not(None)).group_by(Repo.language)
            .order_by(func.count().desc())).all()]


def _split_list(values: list[str] | None) -> list[str]:
    out: list[str] = []
    for v in values or []:
        out.extend(x.strip() for x in v.split(",") if x.strip())
    return out


def fetch(
    languages: list[str] = typer.Option(None, "--languages", "-l",
                                        help="Languages to sample, comma-separated or repeated. "
                                             "Default: every language already in the database."),
    per_cell: int = typer.Option(10, "--per-cell", "-n", help="Repos wanted in each language/stars/push cell."),
    strata: list[str] = typer.Option(None, "--strata", "-s",
                                     help="Push strata to sample (names from SAMPLE_PUSH_STRATA). Default: all."),
    batch_size: int = typer.Option(DEFAULT_BATCH, "--batch-size", help="Repos per GraphQL query."),
    seed: int = typer.Option(None, "--seed", help="Random seed, for a repeatable draw."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show the plan and the queries; call nothing."),
):
    """Add repos to the corpus, drawn separately from every language x stars x last-push cell."""
    init_db()
    langs = _split_list(languages) or _languages_in_db()
    if not langs:
        console.print("No languages given and none in the database. Pass --languages.")
        raise typer.Exit(1)
    known_strata = [s[0] for s in settings.push_strata_list]
    wanted = _split_list(strata)
    unknown = [s for s in wanted if s not in known_strata]
    if unknown:
        console.print(f"Unknown strata {unknown}; known: {known_strata}")
        raise typer.Exit(1)

    cells = build_cells(langs, settings.star_bucket_list, settings.push_strata_list, wanted or None)
    today = datetime.now(timezone.utc).date()
    short, want, points = _plan(cells, per_cell, batch_size)
    console.print(f"{len(cells)} cells ({len(langs)} languages), {short} still short of {per_cell}: "
                  f"about {want} repos to add, about {points} GraphQL points and "
                  f"{short * 4} searches (~{short * 4 * 2.2 / 60:.0f} min at 27 a minute).")
    if dry_run:
        for cell in cells[:3]:
            console.print(f"  e.g. {cell.label}: {cell.query(today)}")
        return

    async def go() -> FetchStats:
        rest, gql = GitHubClient(), GraphQLClient()
        try:
            return await run_fetch(cells, per_cell, rest=rest, gql=gql, rng=random.Random(seed), today=today,
                                   batch_size=batch_size)
        finally:
            await rest.close()
            await gql.close()

    stats = _run_safely(go, "fetch")
    total = sum(stats.added.values())
    console.print(f"Added {total} repos: " + ", ".join(f"{k} {v}" for k, v in sorted(stats.added.items())))
    console.print(f"Cells filled {stats.cells_done}, already full {stats.cells_skipped}; "
                  f"{stats.searches} searches; {stats.gone} not found.")
    console.print(stats.gql.line(total))


# ------------------------------------------------------------------- refresh

@dataclass
class RefreshStats:
    refreshed: int = 0
    gone: list[str] = field(default_factory=list)
    mismatched: list[str] = field(default_factory=list)
    gql: GqlStats = field(default_factory=GqlStats)


async def run_refresh(*, gql: GraphQLClient, limit: int | None = None, only_missing: bool = True,
                      batch_size: int = DEFAULT_BATCH, session_factory: SessionFactory = get_session,
                      out: Console = console) -> RefreshStats:
    stats = RefreshStats()
    with session_factory() as s:
        q = select(Repo.id, Repo.full_name, Repo.language, Repo.github_id).order_by(Repo.id)
        if only_missing:
            q = q.where(Repo.evidence_fetched_at.is_(None))
        if limit:
            q = q.limit(limit)
        todo = s.execute(q).all()
    out.print(f"{len(todo)} rows to refresh, {batch_size} per query.")

    for i in range(0, len(todo), batch_size):
        batch = todo[i:i + batch_size]
        results = await _fetch_batch(gql, [(*_split(r.full_name), r.language) for r in batch], stats.gql)
        now = utcnow()
        with session_factory() as s:
            for row, data in zip(batch, results):
                if data is None:
                    stats.gone.append(row.full_name)
                    continue
                if data.get("github_id") != row.github_id:
                    # The name now belongs to a different repo.
                    stats.mismatched.append(row.full_name)
                    continue
                repo = s.get(Repo, row.id)
                if repo is None:
                    continue
                apply_fetched(repo, data, now)
                stats.refreshed += 1
        done = i + len(batch)
        if (i // batch_size) % 10 == 0 or done == len(todo):
            out.print(f"  {done}/{len(todo)}: refreshed {stats.refreshed}, gone {len(stats.gone)}, "
                      f"points {stats.gql.points}, left {stats.gql.remaining}")
    return stats


def refresh(
    limit: int = typer.Option(None, "--limit", "-n", help="Refresh at most this many rows."),
    only_missing: bool = typer.Option(True, "--only-missing/--all",
                                      help="Skip rows that already have evidence (default), or redo all."),
    batch_size: int = typer.Option(DEFAULT_BATCH, "--batch-size", help="Repos per GraphQL query."),
):
    """Backfill evidence, file tree, README and manifests for rows already stored."""
    init_db()

    async def go() -> RefreshStats:
        gql = GraphQLClient()
        try:
            return await run_refresh(gql=gql, limit=limit, only_missing=only_missing, batch_size=batch_size)
        finally:
            await gql.close()

    stats = _run_safely(go, "refresh")
    console.print(f"Refreshed {stats.refreshed} rows; {len(stats.gone)} not found on GitHub; "
                  f"{len(stats.mismatched)} names now point at a different repo.")
    for name in (stats.gone + stats.mismatched)[:10]:
        console.print(f"  {name}")
    console.print(stats.gql.line(stats.refreshed))


def _run_safely(go, name: str):
    """Run a job; turn a dead token or a long rate limit into one clear message.

    Work already committed stays; the same command resumes where it stopped.
    """
    try:
        return asyncio.run(go())
    except TokenRejectedError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(2)
    except RateLimitError as exc:
        when = ""
        if exc.reset_at:
            when = f" The limit lifts at {datetime.fromtimestamp(exc.reset_at, timezone.utc):%H:%M} UTC."
        console.print(f"[yellow]Stopped: {exc}.{when} Everything so far is saved; "
                      f"run `necromancer {name}` again with the same options to resume.[/yellow]")
        raise typer.Exit(3)
    except ValueError as exc:  # no tokens configured at all
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(2)


# -------------------------------------------------------------------- repair

#: The three loose patterns behind bug 6.1, kept only to find the rows they
#: wrongly marked DEAD.
OLD_LOOSE_PATTERNS = [re.compile(p) for p in ("use .* instead", "moved to .*", "replaced by")]
OLD_STRICT_MARKERS = (
    "this project is deprecated", "this project is no longer maintained", "this project has been deprecated",
    "this project is unmaintained", "this project is abandoned", "this project is archived",
    "this project has been archived", "this project has been sunset", "this project has reached end of life",
    "this project has reached eol", "deprecated in favor of", "superseded by", "successor is",
)


def find_loose_dead(session) -> list[Repo]:
    """DEAD rows that only the loose patterns could have produced."""
    rows = session.scalars(select(Repo).where(
        Repo.status == RepoStatus.DEAD.value, Repo.archived.is_(False),
        (Repo.classified_by.is_(None)) | (Repo.classified_by.in_(("legacy", "heuristic"))),
    )).all()
    hits = []
    for repo in rows:
        text = ((repo.description or "") + " " + (repo.readme or "")[:500]).lower()
        if any(p.search(text) for p in OLD_LOOSE_PATTERNS) and not any(m in text for m in OLD_STRICT_MARKERS):
            hits.append(repo)
    return hits


def repair_dead(dry_run: bool = typer.Option(False, "--dry-run", help="List the rows; change nothing.")):
    """Put rows wrongly marked DEAD by the old loose deprecation patterns (bug 6.1) back to UNKNOWN."""
    init_db()
    with get_session() as s:
        hits = find_loose_dead(s)
        for repo in hits:
            console.print(f"  {repo.full_name}")
            if not dry_run:
                repo.status = RepoStatus.UNKNOWN.value
                repo.classified_by = None
                repo.reason = None
                repo.confidence = None
                repo.prompt_version = None
                repo.analyzed_at = None
        if dry_run:
            s.rollback()
    console.print(f"{len(hits)} rows {'would be' if dry_run else 'were'} reset to UNKNOWN.")


#: Labels nobody has checked: the old pipeline's, and rows with no record of who judged them.
UNVERIFIED_SOURCES = ("legacy",)


def find_kind_suspects(session) -> list[tuple[Repo, KindFinding]]:
    """Unverified "eligible" rows that do not look like a software project.

    Only labels nobody has checked are looked at. A verdict from a current
    model, a maintainer or the community stands, whatever the rules think.
    """
    rows = session.scalars(select(Repo).where(
        Repo.status.in_((RepoStatus.MAINTAINED.value, RepoStatus.COMPLETE.value)),
        (Repo.classified_by.is_(None)) | (Repo.classified_by.in_(UNVERIFIED_SOURCES)),
    ).order_by(Repo.id)).all()
    hits = []
    for repo in rows:
        finding = find_kind_for(repo)
        if finding is not None:
            hits.append((repo, finding))
    return hits


def withdraw_label(repo: Repo) -> None:
    """Back to "not judged yet", exactly as if the old label had never been written."""
    repo.status = RepoStatus.UNKNOWN.value
    repo.classified_by = None
    repo.reason = None
    repo.confidence = None
    repo.prompt_version = None
    repo.analyzed_at = None


def repair_kinds(dry_run: bool = typer.Option(False, "--dry-run", help="List the rows; change nothing.")):
    """Withdraw old, unchecked "eligible" labels from repos that are not software projects.

    Feeds a script refreshes, link catalogues, personal sites and the like
    (see utils/repo_kind.py). Nothing is marked dead: each row goes back to
    UNKNOWN, so it leaves the site and is read again by the next classify run.
    """
    init_db()
    counts: dict[str, int] = {}
    with get_session() as s:
        hits = find_kind_suspects(s)
        for repo, finding in hits:
            counts[finding.kind] = counts.get(finding.kind, 0) + 1
            console.print(f"  {repo.full_name}  [dim]{finding.label}: {finding.evidence}[/dim]", highlight=False)
            if not dry_run:
                withdraw_label(repo)
        if dry_run:
            s.rollback()
    for kind, n in sorted(counts.items(), key=lambda kv: -kv[1]):
        console.print(f"  {n:>4}  {kind}")
    console.print(f"{len(hits)} labels {'would be' if dry_run else 'were'} withdrawn (reset to UNKNOWN).")
    if hits and not dry_run:
        console.print("Run 'necromancer export site' to take them off the site.")


def find_unjudged_thin(session) -> list[tuple[Repo, KindFinding]]:
    """Rows nobody has a verdict for yet that have too little written down to judge.

    Held rows (decision 22) and rows that failed before are not picked by a plain
    classify run, so they are settled here. Benchmark rows are left alone.
    """
    rows = session.scalars(select(Repo).where(
        Repo.classified_by.is_(None),
        Repo.source != "benchmark",
    ).order_by(Repo.id)).all()
    hits = []
    for repo in rows:
        finding = too_little_to_judge(repo)
        if finding is not None:
            hits.append((repo, finding))
    return hits


def settle_thin(dry_run: bool = typer.Option(False, "--dry-run", help="List the rows; change nothing.")):
    """Mark unjudged repos with too little written down to judge as NOTHING_TO_READ (decision 26).

    They leave every queue and stay off the site. A later fetch that finds a real
    README, description or topics puts them back in the classify queue.
    """
    init_db()
    now = utcnow()
    with get_session() as s:
        hits = find_unjudged_thin(s)
        for repo, finding in hits[:20]:
            console.print(f"  {repo.full_name}  [dim]{finding.evidence}[/dim]", highlight=False)
        if len(hits) > 20:
            console.print(f"  ... and {len(hits) - 20} more")
        if not dry_run:
            for repo, finding in hits:
                result = nothing_to_read_result(repo)
                repo.status = result.status.value
                repo.classified_by = result.classified_by
                repo.reason = result.reason
                repo.confidence = None
                repo.prompt_version = None
                repo.analyzed_at = now
                repo.last_error = None
        else:
            s.rollback()
    console.print(f"{len(hits)} rows {'would be' if dry_run else 'were'} marked too little to judge.")


def register(app: typer.Typer) -> None:
    app.command("fetch")(fetch)
    app.command("refresh")(refresh)
    app.command("repair-dead", hidden=True)(repair_dead)
    app.command("repair-kinds", hidden=True)(repair_kinds)
    app.command("settle-thin", hidden=True)(settle_thin)
