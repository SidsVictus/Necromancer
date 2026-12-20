"""``necromancer classify``: run the Archivist over the corpus.

The database is the checkpoint. Each row is written the moment its answer
is in, so a crash or Ctrl-C loses at most the rows still in flight, and the
next run carries on from there.

Which rows are picked:
  - never judged (classified_by empty, no attempts yet): always;
  - failed before (classified_by empty, fewer than --max-attempts tries):
    with --retry-failed;
  - judged by the old pipeline (classified_by = 'legacy'): with
    --reclassify-legacy.

On success the row gets its status, who decided it, the prompt version, the
reason, confidence, summary, category, audience and analyzed_at. On failure
only classify_attempts, last_error and last_attempt_at change: the status
and analyzed_at are left alone, so a failed row never looks judged.
"""
from __future__ import annotations

import asyncio
import signal
import sys
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import typer
from loguru import logger
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from necromancer.agents.archivist import PROMPT_VERSION, Archivist, ArchivistResult, nothing_to_read_result
from necromancer.agents.providers import (
    ProviderConfigError,
    build_chain,
    plan_chain,
)
from necromancer.db.models import ELIGIBLE_STATUSES, INELIGIBLE_STATUSES, Repo, RepoStatus
from necromancer.utils.heuristic_filter import heuristic_classify, should_skip_llm

ORDERS = ("id", "oldest-push", "newest-push", "random")
_STATUS_ORDER = ("MAINTAINED", "COMPLETE", "ABANDONED", "DEAD", "GENERATED", "NOTHING_TO_READ")
_SHORT = {"MAINTAINED": "M", "COMPLETE": "C", "ABANDONED": "A", "DEAD": "D", "GENERATED": "G", "NOTHING_TO_READ": "N"}


@dataclass
class ClassifyOptions:
    limit: int = 0
    providers: str | None = None
    model: str | None = None
    max_attempts: int = 3
    retry_failed: bool = False
    reclassify_legacy: bool = False
    order: str = "id"
    first: str | None = None  # a file of repo names to take before the rest, in its order
    dry_run: bool = False
    concurrency: int = 1


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# Picking rows
# ---------------------------------------------------------------------------

def queue_condition(opts: ClassifyOptions):
    attempts = func.coalesce(Repo.classify_attempts, 0)
    unjudged = Repo.classified_by.is_(None)
    legacy = Repo.classified_by == "legacy"
    retry_window = and_(attempts > 0, attempts < opts.max_attempts)
    parts = [and_(unjudged, attempts == 0)]
    if opts.retry_failed:
        parts.append(and_(unjudged, retry_window))
    if opts.reclassify_legacy:
        parts.append(and_(legacy, attempts == 0))
        if opts.retry_failed:
            parts.append(and_(legacy, retry_window))
    return or_(*parts)


def _ordering(order: str):
    if order == "oldest-push":
        return [Repo.pushed_at.is_(None), Repo.pushed_at.asc(), Repo.id]
    if order == "newest-push":
        return [Repo.pushed_at.is_(None), Repo.pushed_at.desc(), Repo.id]
    if order == "random":
        return [func.random()]
    return [Repo.id]


def read_first(path: str | None) -> dict[str, int]:
    """owner/name (lower case) -> place in the file. A missing file means no preference."""
    if not path or not Path(path).exists():
        return {}
    rank: dict[str, int] = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        name = line.strip().lower()
        if name and not name.startswith("#"):
            rank.setdefault(name, len(rank))
    return rank


def select_queue(session: Session, opts: ClassifyOptions) -> list[int]:
    if opts.order not in ORDERS:
        raise ValueError(f"--order must be one of: {', '.join(ORDERS)}")
    rank = read_first(opts.first)
    if not rank:
        stmt = select(Repo.id).where(queue_condition(opts)).order_by(*_ordering(opts.order))
        if opts.limit and opts.limit > 0:
            stmt = stmt.limit(opts.limit)
        return list(session.scalars(stmt))
    rows = session.execute(select(Repo.id, Repo.full_name).where(queue_condition(opts))
                           .order_by(*_ordering(opts.order))).all()
    named = sorted((r for r in rows if (r.full_name or "").lower() in rank), key=lambda r: rank[r.full_name.lower()])
    rest = [r for r in rows if (r.full_name or "").lower() not in rank]
    ids = [r.id for r in named + rest]
    return ids[:opts.limit] if opts.limit and opts.limit > 0 else ids


def queue_breakdown(session: Session, opts: ClassifyOptions) -> dict[str, int]:
    """How many rows each rule would pick, ignoring --limit."""
    attempts = func.coalesce(Repo.classify_attempts, 0)

    def count(*conds) -> int:
        return session.scalar(select(func.count()).select_from(Repo).where(*conds)) or 0

    out = {"never judged": count(Repo.classified_by.is_(None), attempts == 0)}
    failed = count(Repo.classified_by.is_(None), attempts > 0, attempts < opts.max_attempts)
    gave_up = count(Repo.classified_by.is_(None), attempts >= opts.max_attempts)
    out["failed before" + ("" if opts.retry_failed else " (needs --retry-failed)")] = failed
    out[f"failed {opts.max_attempts}+ times (skipped)"] = gave_up
    legacy = count(Repo.classified_by == "legacy", attempts == 0)
    out["legacy labels" + ("" if opts.reclassify_legacy else " (needs --reclassify-legacy)")] = legacy
    return out


# ---------------------------------------------------------------------------
# Writing rows
# ---------------------------------------------------------------------------

def save_result(session_factory: Callable[[], Session], repo_id: int, result: ArchivistResult,
                now: datetime | None = None) -> bool:
    """Write one outcome and commit. Returns True when it was a verdict."""
    now = now or utcnow()
    session = session_factory()
    try:
        repo = session.get(Repo, repo_id)
        if repo is None:
            return False
        repo.classify_attempts = (repo.classify_attempts or 0) + 1
        repo.last_attempt_at = now
        if result.ok:
            repo.status = result.status
            repo.classified_by = result.classified_by or "unknown"
            repo.prompt_version = PROMPT_VERSION if result.source == "llm" else None
            repo.reason = result.reason
            repo.confidence = result.confidence
            repo.summary = result.summary
            repo.category = result.category
            repo.audience = result.audience
            repo.analyzed_at = now
            repo.last_error = None
        else:
            who = result.classified_by or "llm"
            repo.last_error = f"{who}: {result.problem or result.reason}"[:2000]
        session.commit()
        return result.ok
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def load_repo(session_factory: Callable[[], Session], repo_id: int) -> Repo | None:
    session = session_factory()
    try:
        repo = session.get(Repo, repo_id)
        if repo is not None:
            session.expunge(repo)
        return repo
    finally:
        session.close()


# ---------------------------------------------------------------------------
# The tally
# ---------------------------------------------------------------------------

@dataclass
class Tally:
    total: int = 0
    done: int = 0
    statuses: Counter = field(default_factory=Counter)
    failed: int = 0
    heuristic: int = 0
    by_source: Counter = field(default_factory=Counter)
    started: float = field(default_factory=time.monotonic)
    stopped_reason: str | None = None

    def record(self, result: ArchivistResult) -> None:
        self.done += 1
        if result.ok:
            self.statuses[result.status.value] += 1
            self.by_source[result.classified_by or "?"] += 1
            if result.source == "heuristic":
                self.heuristic += 1
        else:
            self.failed += 1

    @property
    def eligible(self) -> int:
        return sum(self.statuses[s.value] for s in ELIGIBLE_STATUSES)

    @property
    def ineligible(self) -> int:
        return sum(self.statuses[s.value] for s in INELIGIBLE_STATUSES)

    def rate(self) -> float:
        elapsed = time.monotonic() - self.started
        return self.done / elapsed * 60 if elapsed > 0 else 0.0

    def line(self) -> str:
        counts = " ".join(f"{_SHORT[s]}{self.statuses[s]}" for s in _STATUS_ORDER)
        return (f"{counts} | eligible {self.eligible} ineligible {self.ineligible} "
                f"failed {self.failed} | heuristic {self.heuristic} | {self.rate():.1f}/min")

    def summary(self) -> list[str]:
        lines = [
            f"Rows finished: {self.done} of {self.total}",
            "  " + ", ".join(f"{s} {self.statuses[s]}" for s in _STATUS_ORDER),
            f"  eligible {self.eligible}, ineligible {self.ineligible}, "
            f"too little to judge {self.statuses[RepoStatus.NOTHING_TO_READ.value]}, failed {self.failed} "
            f"(failed rows keep their old status and can be retried with --retry-failed)",
        ]
        if self.by_source:
            lines.append("  decided by: " + ", ".join(f"{k} {v}" for k, v in self.by_source.most_common()))
        return lines


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------

class ClassifyRun:
    """One pass over the queue. ``stop`` ends it after the rows in flight."""

    def __init__(self, opts: ClassifyOptions, archivist: Archivist,
                 session_factory: Callable[[], Session], out: Callable[[str], None] = print):
        self.opts = opts
        self.archivist = archivist
        self.session_factory = session_factory
        self.out = out
        self.stop = asyncio.Event()
        self.tally = Tally()
        self.deferred = False
        self.interrupted = False

    async def run(self, ids: list[int]) -> Tally:
        self.tally = Tally(total=len(ids))
        queue = deque(ids)
        width = len(str(len(ids)))

        async def worker() -> None:
            while queue and not self.stop.is_set():
                repo_id = queue.popleft()
                repo = load_repo(self.session_factory, repo_id)
                if repo is None:
                    continue
                started = time.monotonic()
                result = await self.archivist.classify(repo)
                if result.deferred:
                    # Nothing was sent: do not count it against the row.
                    self.tally.stopped_reason = (
                        f"{result.problem}. Rows finished so far are saved; run again later.")
                    self.deferred = True
                    self.stop.set()
                    return
                save_result(self.session_factory, repo_id, result)
                self.tally.record(result)
                if result.ok:
                    outcome = f"{result.status.value:<10} {result.classified_by}"
                else:
                    outcome = f"FAILED     {(result.problem or '')[:90]}"
                self.out(f"[{self.tally.done:>{width}}/{len(ids)}] {repo.full_name[:48]:<48} {outcome} "
                         f"({time.monotonic() - started:.1f}s) | {self.tally.line()}")

        workers = [asyncio.create_task(worker()) for _ in range(max(1, self.opts.concurrency))]
        try:
            await asyncio.gather(*workers)
        finally:
            for w in workers:
                w.cancel()
        return self.tally


def dry_run(opts: ClassifyOptions, session_factory: Callable[[], Session],
            out: Callable[[str], None] = print, archivist: Archivist | None = None) -> dict:
    """Show what a run would do. Sends nothing and writes nothing."""
    out("DRY RUN: nothing is sent and nothing is written.")
    out(f"Prompt version: {PROMPT_VERSION}")
    try:
        plan = plan_chain(opts.providers, opts.model)
        out("Provider chain, in order:")
        for line in plan.describe():
            out(f"  {line}")
        if not plan.usable:
            out("  (no provider is usable yet, so a real run would stop here)")
    except ProviderConfigError as exc:
        out(f"Provider chain: {exc}")

    archivist = archivist or Archivist(_NoCalls())
    session = session_factory()
    try:
        for label, n in queue_breakdown(session, opts).items():
            out(f"  {label}: {n}")
        ids = select_queue(session, opts)
    finally:
        session.close()
    out(f"Rows this run would take: {len(ids)} (order: {opts.order}"
        f"{', limit ' + str(opts.limit) if opts.limit else ''})")

    heuristic = Counter()
    llm_rows = 0
    est_tokens = 0
    first_prompt: tuple[str, str] | None = None
    shown = 0
    for repo_id in ids:
        repo = load_repo(session_factory, repo_id)
        if repo is None:
            continue
        h = heuristic_classify(repo)
        thin = None if should_skip_llm(h) else nothing_to_read_result(repo, h)
        if should_skip_llm(h):
            heuristic[h.status.value] += 1
            line = f"heuristic {h.status.value} ({'; '.join(h.reasons)[:70]}), no LLM call"
        elif thin is not None:
            heuristic[thin.status.value] += 1
            line = "too little written down to judge, no LLM call"
        else:
            prompt = archivist._format_prompt(repo)
            tokens = len(prompt) // 4
            llm_rows += 1
            est_tokens += tokens
            line = f"LLM call, prompt about {tokens:,} tokens"
            if first_prompt is None:
                first_prompt = (repo.full_name, prompt)
        if shown < 25:
            out(f"  {repo.full_name[:48]:<48} -> {line}")
            shown += 1
    if len(ids) > shown:
        out(f"  ... and {len(ids) - shown} more")
    out(f"LLM calls needed: {llm_rows} (prompts about {est_tokens:,} tokens in total, before answers)")
    if heuristic:
        out("Settled by a rule without a call: " + ", ".join(f"{k} {v}" for k, v in heuristic.items()))
    if first_prompt:
        out("")
        out(f"Full prompt for {first_prompt[0]}:")
        out("-" * 72)
        out(first_prompt[1])
        out("-" * 72)
    return {"rows": len(ids), "llm_calls": llm_rows, "heuristic": dict(heuristic), "prompt_tokens": est_tokens}


class _NoCalls:
    """Stands in for a provider in a dry run; any call is a bug."""
    name, model = "dry-run", "none"

    async def complete(self, prompt: str):  # pragma: no cover - must never run
        raise RuntimeError("dry run tried to call a provider")

    async def close(self) -> None:
        return None


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

def _no_provider_message(exc: Exception) -> str:
    return (
        f"Cannot classify: {exc}\n\n"
        "Name the providers to use and give each a model and a key, for example in .env:\n"
        "  ARCHIVIST_PROVIDERS=nim,groq\n"
        "  ARCHIVIST_NIM_MODEL=<model id>      NVIDIA_API_KEY=<key>\n"
        "  ARCHIVIST_GROQ_MODEL=<model id>     GROQ_API_KEY=<key>\n"
        "or pass --providers and --model. Run with --dry-run to check the set-up without spending anything."
    )


async def _main(opts: ClassifyOptions, session_factory, out) -> int:
    session = session_factory()
    try:
        ids = select_queue(session, opts)
    finally:
        session.close()
    if not ids:
        out("Nothing to classify. Use --retry-failed or --reclassify-legacy to widen the queue.")
        return 0

    try:
        archivist = Archivist(build_chain(opts.providers, opts.model))
    except ProviderConfigError as exc:
        out(_no_provider_message(exc))
        return 2

    out(f"Classifying {len(ids)} rows with {archivist.provider.name} "
        f"(prompt {PROMPT_VERSION}, concurrency {opts.concurrency}). Ctrl-C stops after the rows in flight.")
    run = ClassifyRun(opts, archivist, session_factory, out)

    loop = asyncio.get_running_loop()
    previous = signal.getsignal(signal.SIGINT)

    def on_interrupt(signum, frame):
        if run.stop.is_set():
            raise KeyboardInterrupt
        out("\nStopping after the rows in flight. Press Ctrl-C again to quit at once.")
        loop.call_soon_threadsafe(run.stop.set)
        run.interrupted = True
        run.tally.stopped_reason = "stopped by Ctrl-C"

    try:
        signal.signal(signal.SIGINT, on_interrupt)
    except ValueError:  # not the main thread: keep the default behaviour
        previous = None
    try:
        await run.run(ids)
    except (KeyboardInterrupt, asyncio.CancelledError):
        run.tally.stopped_reason = "interrupted; rows in flight were not saved and will be picked up next time"
        raise
    finally:
        if previous is not None:
            signal.signal(signal.SIGINT, previous)
        out("")
        for line in run.tally.summary():
            out(line)
        stats = archivist.provider.get_stats() if hasattr(archivist.provider, "get_stats") else {}
        for label, s in stats.items():
            lim = s.get("limiter", {})
            out(f"  {label}: {s.get('ok', 0)} ok, {s.get('failed', 0)} failed tries, "
                f"{s.get('tokens', 0):,} tokens, waited {lim.get('total_wait_s', 0)}s for rate limits"
                f"{', parked ' + str(s['parked_for']) + 's' if s.get('parked_for') else ''}")
        if run.tally.stopped_reason:
            out(f"Stopped early: {run.tally.stopped_reason}")
        await archivist.close()
    if run.deferred:
        return 3
    return 130 if run.interrupted else 0


def classify(
    limit: int = typer.Option(0, "--limit", "-n", help="Take at most this many rows (0 = all)."),
    providers: str = typer.Option(None, "--providers", "-p",
                                  help="Providers to try, in order, e.g. nim,groq. Default: ARCHIVIST_PROVIDERS."),
    model: str = typer.Option(None, "--model", "-m",
                              help="Model id for a single provider, or name=model pairs: nim=a/b,groq=c/d."),
    max_attempts: int = typer.Option(3, "--max-attempts", help="Give up on a row after this many failed tries."),
    retry_failed: bool = typer.Option(False, "--retry-failed", help="Also retry rows that failed before."),
    reclassify_legacy: bool = typer.Option(False, "--reclassify-legacy",
                                           help="Also re-judge rows labelled by the old pipeline."),
    order: str = typer.Option("id", "--order", help="Queue order: id, oldest-push, newest-push or random."),
    first: str = typer.Option(None, "--first", help="File of owner/name lines to judge before the rest, in "
                                                    "its order (the rest follow --order)."),
    dry_run_: bool = typer.Option(False, "--dry-run", help="Show what would be sent, including one full prompt. "
                                                           "Sends nothing, writes nothing."),
    concurrency: int = typer.Option(1, "--concurrency", "-c", help="Rows in flight at once."),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show retries and pacing as they happen."),
) -> None:
    """Judge repositories with the Archivist and save each verdict as it arrives."""
    from necromancer.db.session import SessionLocal, init_db

    if order not in ORDERS:
        raise typer.BadParameter(f"choose one of: {', '.join(ORDERS)}", param_hint="--order")
    logger.remove()
    logger.add(sys.stderr, level="INFO" if verbose else "WARNING")

    init_db()
    opts = ClassifyOptions(limit=limit, providers=providers, model=model, max_attempts=max(1, max_attempts),
                           retry_failed=retry_failed, reclassify_legacy=reclassify_legacy, order=order, first=first,
                           dry_run=dry_run_, concurrency=max(1, concurrency))
    out = typer.echo
    if opts.dry_run:
        try:
            dry_run(opts, SessionLocal, out)
        except ProviderConfigError as exc:
            out(f"Cannot plan the run: {exc}")
            raise typer.Exit(2)
        return
    try:
        code = asyncio.run(_main(opts, SessionLocal, out))
    except KeyboardInterrupt:
        out("Quit. Every row finished before the interrupt is saved.")
        raise typer.Exit(130)
    if code:
        raise typer.Exit(code)


def register(app: typer.Typer) -> None:
    app.command("classify")(classify)


def main() -> None:
    """Run ``classify`` on its own (used by scripts/classify_worker.py)."""
    standalone = typer.Typer(add_completion=False)
    standalone.command()(classify)
    standalone()
