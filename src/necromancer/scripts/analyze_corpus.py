import asyncio
import json
import time
import typer
from datetime import datetime, timezone
from loguru import logger
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, TaskProgressColumn

from necromancer.db.session import init_db, get_session
from necromancer.db.models import Repo, RepoStatus
from necromancer.agents.archivist import get_archivist, ArchivistResult
from necromancer.utils.heuristic_filter import heuristic_classify, should_skip_llm

app = typer.Typer()
console = Console()


def needs_reclassification(repo: Repo) -> bool:
    """Section 6: Never reclassify a repo that hasn't changed."""
    from sqlalchemy import inspect as sa_inspect
    state = sa_inspect(repo)
    # Check if analyzed_at is loaded (not expired/detached)
    if 'analyzed_at' not in state.dict:
        return True
    analyzed_at = repo.analyzed_at
    if analyzed_at is None:
        return True
    pushed_at = repo.pushed_at
    if isinstance(pushed_at, str):
        for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S.%fZ"):
            try:
                pushed_at = datetime.strptime(pushed_at, fmt).replace(tzinfo=timezone.utc)
                break
            except ValueError:
                continue
    if pushed_at and isinstance(pushed_at, datetime):
        if pushed_at.tzinfo is None:
            pushed_at = pushed_at.replace(tzinfo=timezone.utc)
        if analyzed_at.tzinfo is None:
            analyzed_at = analyzed_at.replace(tzinfo=timezone.utc)
        return pushed_at > analyzed_at
    return True


@app.command()
def main(
    provider: str = typer.Option("nim", "--provider", "-p"),
    batch_size: int = typer.Option(1, "--batch", "-b", help="Repos per LLM call (NIM: always 1, Groq: use 1 due to 8K TPM)"),
    limit: int = typer.Option(0, "--limit", "-n"),
    pace_seconds: float = typer.Option(1.5, "--pace", help="Seconds between LLM calls"),
):
    init_db()
    console.print(f"[green]Starting batch Archivist with {provider} (batch_size={batch_size}, pace={pace_seconds}s)[/green]")

    with get_session() as session:
        query = session.query(Repo).filter(
            Repo.status.in_([RepoStatus.UNKNOWN, None])
        )
        if limit:
            query = query.limit(limit)
        repos = query.all()
        session.expunge_all()

    console.print(f"Found {len(repos)} repos to classify")
    asyncio.run(run_batch(provider, repos, batch_size, pace_seconds))


async def run_batch(provider: str, repos: list[Repo], batch_size: int, pace_seconds: float = 2.5):
    archivist = await get_archivist(provider)
    use_single = provider == "nim"  # NIMProvider doesn't support batch prompts
    try:
        total = len(repos)
        processed = 0
        eligible_count = 0
        ineligible_count = 0
        unknown_count = 0
        skipped_count = 0
        rate_limit_hits = 0
        last_call_end = 0.0
        start_time = time.monotonic()

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TaskProgressColumn(),
            console=console,
            disable=True,
        ) as progress:
            task = progress.add_task("Classifying repos", total=total)

            for i in range(0, total, batch_size):
                batch = repos[i:i + batch_size]

                need_classify = [r for r in batch if needs_reclassification(r)]
                skipped_count += len(batch) - len(need_classify)

                if not need_classify:
                    progress.update(task, advance=len(batch))
                    continue

                # Pace: wait the remaining time since last LLM call completed
                now = time.monotonic()
                wait = pace_seconds - (now - last_call_end)
                if wait > 0:
                    await asyncio.sleep(wait)

                batch_start = time.monotonic()
                batch_num = i // batch_size + 1

                if use_single:
                    # NIM: classify one repo at a time with circuit-breaker
                    for repo in need_classify:
                        try:
                            result = await archivist.classify(repo)
                        except Exception as e:
                            logger.error(f"Classify failed for {repo.full_name}: {e}")
                            result = ArchivistResult(
                                status=RepoStatus.UNKNOWN,
                                reason=f"LLM failed: {type(e).__name__}",
                            )

                        with get_session() as session:
                            db_repo = session.query(Repo).filter(Repo.github_id == repo.github_id).first()
                            if db_repo:
                                db_repo.status = result.status
                                db_repo.analyzed_at = datetime.now(timezone.utc)
                                session.add(db_repo)

                        if result.status in (RepoStatus.COMPLETE, RepoStatus.MAINTAINED):
                            eligible_count += 1
                        elif result.status in (RepoStatus.ABANDONED, RepoStatus.DEAD):
                            ineligible_count += 1
                        else:
                            unknown_count += 1

                        if "429" in (result.reason or "") or "rate" in (result.reason or "").lower():
                            rate_limit_hits += 1

                        processed += 1
                        progress.update(task, advance=1)

                        # Log progress every 10 repos
                        if processed % 10 == 0:
                            elapsed = time.monotonic() - start_time
                            rate = processed / elapsed * 60 if elapsed > 0 else 0
                            stats = archivist.provider.get_stats() if hasattr(archivist.provider, 'get_stats') else {}
                            logger.info(
                                f"Progress: {processed}/{total} ({processed/total*100:.0f}%) "
                                f"rate={rate:.1f}/min retries={stats.get('total_retries', '?')} "
                                f"failures={stats.get('total_failures', '?')}"
                            )
                else:
                    # Groq: batch classification
                    console.print(f"  Batch {batch_num}: sending {len(need_classify)} repos...")
                    results = await archivist.classify_batch(need_classify)

                    for repo, result in zip(need_classify, results):
                        with get_session() as session:
                            db_repo = session.query(Repo).filter(Repo.github_id == repo.github_id).first()
                            if db_repo:
                                db_repo.status = result.status
                                db_repo.analyzed_at = datetime.now(timezone.utc)
                                session.add(db_repo)

                        if result.status in (RepoStatus.COMPLETE, RepoStatus.MAINTAINED):
                            eligible_count += 1
                        elif result.status in (RepoStatus.ABANDONED, RepoStatus.DEAD):
                            ineligible_count += 1
                        else:
                            unknown_count += 1

                        if "429" in (result.reason or "") or "rate" in (result.reason or "").lower():
                            rate_limit_hits += 1

                        processed += 1
                        progress.update(task, advance=1)

                batch_elapsed = time.monotonic() - batch_start
                last_call_end = time.monotonic()

                console.print(
                    f"  Batch {batch_num} done in {batch_elapsed:.1f}s "
                    f"({processed}/{total} processed)"
                )

        # Final stats
        total_time = time.monotonic() - start_time
        console.print(f"\n[green]Done![/green]")
        console.print(f"  Processed: {processed}")
        console.print(f"  Skipped (unchanged): {skipped_count}")
        console.print(f"  Eligible (COMPLETE+MAINTAINED): {eligible_count}")
        console.print(f"  Ineligible (ABANDONED+DEAD): {ineligible_count}")
        console.print(f"  Unknown (LLM errors): {unknown_count}")
        console.print(f"  429 rate-limit hits: {rate_limit_hits}")
        console.print(f"  Total time: {total_time:.0f}s ({total_time/60:.1f} min)")
        if processed > 0:
            console.print(f"  Throughput: {processed/total_time*60:.1f} repos/min")

        if hasattr(archivist.provider, 'get_stats'):
            stats = archivist.provider.get_stats()
            console.print(f"  Provider stats: {json.dumps(stats)}")

    finally:
        await archivist.close()


if __name__ == "__main__":
    app()
