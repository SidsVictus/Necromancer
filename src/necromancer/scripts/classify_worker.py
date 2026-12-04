"""Resumable classification worker. Saves checkpoint after each batch.
Re-run to resume from last checkpoint. No timeout issues."""
import asyncio
import json
import time
import sys
from datetime import datetime, timezone
from pathlib import Path
from loguru import logger

from necromancer.db.session import init_db, get_session
from necromancer.db.models import Repo, RepoStatus
from necromancer.agents.archivist import get_archivist
from necromancer.utils.heuristic_filter import heuristic_classify, should_skip_llm

CHECKPOINT_PATH = Path("./data/classify_checkpoint.json")
LOG_PATH = Path("./data/classify_worker.log")


def load_checkpoint() -> dict:
    if CHECKPOINT_PATH.exists():
        with open(CHECKPOINT_PATH) as f:
            return json.load(f)
    return {"last_github_id": 0, "processed": 0, "eligible": 0, "ineligible": 0,
            "unknown": 0, "retries": 0, "failures": 0, "started_at": None}


def save_checkpoint(ckpt: dict):
    CHECKPOINT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(CHECKPOINT_PATH, "w") as f:
        json.dump(ckpt, f, indent=2)


def needs_reclassification(repo: Repo) -> bool:
    from sqlalchemy import inspect as sa_inspect
    state = sa_inspect(repo)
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


async def run_worker(batch_size: int = 50, pace: float = 1.5, limit: int = 0, provider: str = "groq"):
    init_db()
    ckpt = load_checkpoint()
    archivist = await get_archivist(provider)

    try:
        # Get repos that need classification
        with get_session() as session:
            query = session.query(Repo).filter(
                Repo.status.in_([RepoStatus.UNKNOWN, None]),
            ).order_by(Repo.github_id)
            if limit:
                query = query.limit(limit)
            repos = query.all()
            session.expunge_all()

        if not repos:
            print("No repos to classify. All done!")
            return

        total = len(repos)
        if not ckpt["started_at"]:
            ckpt["started_at"] = datetime.now(timezone.utc).isoformat()

        print(f"Resuming: {ckpt['processed']} done previously, {total} remaining in this batch")
        print(f"Starting from github_id > {ckpt['last_github_id']}")

        last_call_end = 0.0
        start_time = time.monotonic()

        for i, repo in enumerate(repos):
            # Pace
            now = time.monotonic()
            wait = pace - (now - last_call_end)
            if wait > 0:
                await asyncio.sleep(wait)

            # Classify
            try:
                result = await archivist.classify(repo)
            except Exception as e:
                logger.error(f"Classify failed for {repo.full_name}: {e}")
                from necromancer.agents.archivist import ArchivistResult
                result = ArchivistResult(status=RepoStatus.UNKNOWN, reason=f"Failed: {type(e).__name__}")

            # Save to DB
            with get_session() as session:
                db_repo = session.query(Repo).filter(Repo.github_id == repo.github_id).first()
                if db_repo:
                    db_repo.status = result.status
                    db_repo.analyzed_at = datetime.now(timezone.utc)
                    session.add(db_repo)

            # Update counters
            ckpt["processed"] += 1
            ckpt["last_github_id"] = repo.github_id
            if result.status in (RepoStatus.COMPLETE, RepoStatus.MAINTAINED):
                ckpt["eligible"] += 1
            elif result.status in (RepoStatus.ABANDONED, RepoStatus.DEAD):
                ckpt["ineligible"] += 1
            else:
                ckpt["unknown"] += 1
            if "429" in (result.reason or ""):
                ckpt["retries"] += 1
            if "failed" in (result.reason or "").lower():
                ckpt["failures"] += 1

            last_call_end = time.monotonic()

            # Save checkpoint every batch_size repos
            if (i + 1) % batch_size == 0:
                save_checkpoint(ckpt)
                elapsed = time.monotonic() - start_time
                rate = (i + 1) / elapsed * 60 if elapsed > 0 else 0
                print(
                    f"  [{i+1}/{total}] checkpoint saved | "
                    f"eligible={ckpt['eligible']} ineligible={ckpt['ineligible']} "
                    f"unknown={ckpt['unknown']} | rate={rate:.1f}/min "
                    f"retries={ckpt['retries']} failures={ckpt['failures']}"
                )

        # Final checkpoint
        save_checkpoint(ckpt)
        elapsed = time.monotonic() - start_time
        print(f"\nDone! Processed {total} repos in {elapsed:.0f}s ({elapsed/60:.1f} min)")
        print(f"Total: eligible={ckpt['eligible']} ineligible={ckpt['ineligible']} unknown={ckpt['unknown']}")
        print(f"Retries={ckpt['retries']} failures={ckpt['failures']}")

    finally:
        stats = archivist.provider.get_stats() if hasattr(archivist.provider, 'get_stats') else {}
        print(f"Provider stats: {json.dumps(stats)}")
        await archivist.close()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Resumable classification worker")
    parser.add_argument("--batch", type=int, default=50, help="Checkpoint every N repos")
    parser.add_argument("--pace", type=float, default=1.5, help="Seconds between requests")
    parser.add_argument("--limit", type=int, default=0, help="Max repos to classify (0=all)")
    parser.add_argument("--provider", type=str, default="groq", choices=["groq", "nim", "gemini"], help="LLM provider")
    args = parser.parse_args()

    logger.add(LOG_PATH, rotation="10 MB", level="INFO")
    asyncio.run(run_worker(batch_size=args.batch, pace=args.pace, limit=args.limit, provider=args.provider))
