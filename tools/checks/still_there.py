"""Still there? Take repos off the site once their owner deletes them or makes them private.

    python tools/checks/still_there.py check picks     # the daily picks, today and the days built ahead
    python tools/checks/still_there.py check pool      # every repo the site may show, plus ones marked gone
    python tools/checks/still_there.py run             # picks every 30 minutes, the whole pool once a UTC day

A gone repo gets repos.gone_at, and the site export skips it from then on (export/shape.eligible_filter);
the autopublisher puts that live within 30 minutes. A repo marked gone that GitHub finds again (made
public again) has the mark cleared on the next pool check, as does any fetch that finds it.
How a repo is judged gone: necromancer/github/presence.py (only a confirmed 404 by id counts).

Started and restarted by the trial keeper. Log: data/trial/still_there.log. Stop: data/trial/STOP_STILL_THERE.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

TRIAL = ROOT / "data" / "trial"
LOG = TRIAL / "still_there.log"
STATE = TRIAL / "still_there.json"
STOP = TRIAL / "STOP_STILL_THERE"
PICKS_EVERY = 30 * 60


def say(msg: str) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    except ValueError:
        return {}


def save_state(**changes) -> None:
    STATE.write_text(json.dumps(load_state() | changes), encoding="utf-8")


def rows_for(scope: str) -> list[tuple[int, str, int]]:
    """picks: the daily picks from yesterday on, not yet marked gone.
    pool: every repo whose verdict lets it be shown, gone or not (so a repo made public again comes back)."""
    from sqlalchemy import select

    from necromancer.db.models import DailyFeed, Repo
    from necromancer.db.session import get_session
    from necromancer.export.shape import verdict_filter

    cols = (Repo.id, Repo.full_name, Repo.github_id)
    with get_session() as s:
        if scope == "picks":
            since = datetime.combine(datetime.now(timezone.utc).date() - timedelta(days=1), datetime.min.time())
            ids = select(DailyFeed.repo_id).where(DailyFeed.date >= since)
            q = select(*cols).where(Repo.id.in_(ids), Repo.gone_at.is_(None))
        else:
            q = select(*cols).where(*verdict_filter())
        return [tuple(r) for r in s.execute(q.order_by(Repo.id)).all()]


def mark(gone: list[int], there: list[int]) -> int:
    """Set gone_at on confirmed-gone rows; clear it on rows found again. Returns how many came back."""
    from sqlalchemy import update

    from necromancer.db.models import Repo
    from necromancer.db.session import get_session

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    back = 0
    with get_session() as s:
        for i in range(0, len(gone), 500):
            s.execute(update(Repo).where(Repo.id.in_(gone[i:i + 500]), Repo.gone_at.is_(None)).values(gone_at=now))
        for i in range(0, len(there), 500):
            back += s.execute(update(Repo).where(Repo.id.in_(there[i:i + 500]), Repo.gone_at.is_not(None))
                              .values(gone_at=None)).rowcount or 0
    return back


async def check_scope(scope: str) -> dict:
    from necromancer.db.session import init_db
    from necromancer.github.client import GitHubClient
    from necromancer.github.graphql_client import GraphQLClient
    from necromancer.github.presence import check

    init_db()
    rows = rows_for(scope)
    gql, rest = GraphQLClient(min_interval=1.0), GitHubClient()
    try:
        found = await check(gql, rest, rows)
    finally:
        await gql.close()
        await rest.close()
    back = mark(found.gone, found.there)
    names = {r[0]: r[1] for r in rows}
    gone_names = [names[i] for i in found.gone]
    summary = {"scope": scope, "checked": len(rows), "gone": len(found.gone), "back": back,
               "unsure": len(found.unsure), "renamed": len(found.moved), "points": gql.total_cost}
    say(f"{scope}: {json.dumps(summary)}" + (f"; gone: {', '.join(gone_names[:20])}" if gone_names else ""))
    return summary


def cmd_check(args) -> int:
    asyncio.run(check_scope(args.scope))
    return 0


def cmd_run(_args) -> int:
    from necromancer.github.client import TokenRejectedError

    if STOP.exists():
        say("stop file is there; not starting")
        return 0
    say("still-there check started")
    while not STOP.exists():
        today = datetime.now(timezone.utc).date().isoformat()
        try:
            if load_state().get("pool_day") != today:
                asyncio.run(check_scope("pool"))
                save_state(pool_day=today)
            else:
                asyncio.run(check_scope("picks"))
        except TokenRejectedError:
            say("GitHub refused the project's token; stopping")
            return 2
        except Exception as exc:  # keep going; the keeper restarts us if we die anyway
            say(f"check failed: {type(exc).__name__}: {str(exc)[:200]}")
        end = time.time() + PICKS_EVERY
        while time.time() < end and not STOP.exists():
            time.sleep(min(60, end - time.time()))
    say("stop file found")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="one pass")
    c.add_argument("scope", choices=["picks", "pool"])
    c.set_defaults(func=cmd_check)
    r = sub.add_parser("run", help="picks every 30 minutes, the pool once a UTC day")
    r.set_defaults(func=cmd_run)
    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
