"""Trial intake: bring new repos into the database every hour, to test Bolt and the trial classifier on them.

    python tools/checks/trial_intake.py run --hours 12
    python tools/checks/trial_intake.py run --hours 12 --census 500 --sampler-step 3
    python tools/checks/trial_intake.py status

What one hour does (the sweep rests while --pile-cap repos already wait for a judge, so the judges always
have about a day of work but repos never wait long enough to go stale; the star search runs every hour):
  1. Census repos. Random pages of GitHub's list of every public repo (GET /repositories?since=), the v4
     sieve on GitHub's own facts (fork, mirror, archived, disabled or locked, empty, no README, kind rules
     that need no README), then the project's full fetch for the survivors. They are added as UNKNOWN rows
     with source "census-trial". These are mostly repos with no stars, the kind the census will be full of.
     The very first hour also brings in the survivors of the 10,000 random repos already looked up in
     step M2 (data/census_probe), so the first batch is large.
  2. Sampler repos (run alongside the census since 30 Dec). The project's own `necromancer fetch` for the five main languages, a few more repos per
     language, stars and push cell each hour (10 to 5,000 stars, like the rest of the database).

Every repo added is written to data/trial/intake/added.jsonl with its hour and source, so a test knows
exactly which repos are new and a classifier never trains on them. Nothing is classified here.
Stop: create data/trial/intake/STOP, or let --hours run out. Starting again carries on (pages already
read are not read again, repos already stored are skipped).
"""
from __future__ import annotations

import argparse
import asyncio
import ctypes
import json
import os
import random
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(HERE))

import measure_census as mc  # noqa: E402  (reuses the M2 query, facts parser and sieve rules)

OUT = ROOT / "data" / "trial" / "intake"
DB_PATH = ROOT / "data" / "necromancer.db"
PROBE = ROOT / "data" / "census_probe"
MAIN_LANGUAGES = "Go,TypeScript,Rust,Python,JavaScript"
SOURCE = "census-trial"
STRATUM = "census-random"
NECROMANCER = Path(sys.executable).parent / "Scripts" / "necromancer.exe"


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def stamp(dt: datetime | None = None) -> str:
    return (dt or now_utc()).isoformat(timespec="seconds")


def log(msg: str) -> None:
    print(f"{datetime.now().strftime('%H:%M:%S')} {msg}", flush=True)


def keep_awake(on: bool) -> None:
    if sys.platform == "win32":
        try:
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000001 if on else 0x80000000)
        except Exception:  # noqa: BLE001
            pass


def db_query(sql: str, params: tuple = ()) -> list[tuple]:
    for attempt in range(10):
        try:
            con = sqlite3.connect(f"file:{DB_PATH.as_posix()}?mode=ro", uri=True, timeout=30)
            try:
                return con.execute(sql, params).fetchall()
            finally:
                con.close()
        except sqlite3.OperationalError:
            time.sleep(3 * (attempt + 1))
    raise RuntimeError("database stayed locked")


def load_state() -> dict:
    path = OUT / "state.json"
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            pass
    return {"hours_done": 0, "probe_seeded": False, "sampler_per_cell": None}


def save_state(state: dict) -> None:
    (OUT / "state.json").write_text(json.dumps(state, indent=1), encoding="utf-8")


def record(rows: list[dict]) -> None:
    mc.append_jsonl(OUT / "added.jsonl", rows)


# ---------------------------------------------------------------------------
# Census repos
# ---------------------------------------------------------------------------

async def cheap_facts(gql, node_ids: list[str]) -> list[dict]:
    """GitHub's own facts for the sieve, 40 repos a query (the M2 query)."""
    from necromancer.github.graphql_client import GraphQLError

    out: list[dict] = []

    async def look_up(ids: list[str], tries: int = 0) -> list[dict]:
        try:
            body = await gql.query(mc.GQL, {"ids": ids})
        except (GraphQLError, ValueError):  # ValueError: GitHub now and then answers with an empty, non-JSON body
            if len(ids) > 1:
                half = len(ids) // 2
                return await look_up(ids[:half]) + await look_up(ids[half:])
            if tries < 2:
                await asyncio.sleep(10 * (tries + 1))
                return await look_up(ids, tries + 1)
            return [{"node_id": ids[0], "found": None}]
        nodes = ((body.get("data") or {}).get("nodes")) or [None] * len(ids)
        return [mc.facts_from_node(n) if n else {"node_id": nid, "found": False} for nid, n in zip(ids, nodes)]

    # The queries of one page go together (each takes about 3.5 s, mostly GitHub's own time).
    parts = await asyncio.gather(*(look_up(node_ids[i:i + 40]) for i in range(0, len(node_ids), 40)))
    for part in parts:
        out.extend(part)
    return out


def survives(facts: dict) -> bool:
    return bool(facts.get("found")) and not any(hit for _, hit in mc.sieve_rules(facts, "github"))


async def store_full(gql, survivors: list[dict], known: set[int], hour: int, how: str, parallel: int = 6) -> int:
    """The project's full fetch for the survivors, added as new UNKNOWN rows. Returns how many were added.

    Batches of 10 go to GitHub `parallel` at a time (one batch takes about 6 s, mostly GitHub's own time)."""
    from necromancer.db.session import get_session
    from necromancer.github.store import new_repo, utcnow
    from sqlalchemy.exc import IntegrityError

    added = 0
    gate = asyncio.Semaphore(parallel)

    async def one(batch: list[dict]) -> None:
        nonlocal added
        targets = []
        for f in batch:
            owner, _, name = (f.get("full_name") or "").partition("/")
            targets.append((owner, name, f.get("language")))
        async with gate:
            results = await gql.fetch_many(targets)
        now, keep = utcnow(), []
        for f, data in zip(batch, results):
            if not data:
                continue
            gid = data.get("github_id")
            if gid != f.get("github_id") or gid in known or data.get("is_fork") or data.get("archived"):
                continue
            if not (data.get("readme") or "").strip():
                continue  # the sieve saw a README file, but it is blank or under a name the fetch does not read
            known.add(gid)
            keep.append(data)
        saved = []
        try:
            with get_session() as s:
                s.add_all(new_repo(d, stratum=STRATUM, source=SOURCE, now=now) for d in keep)
            saved = keep
        except IntegrityError:  # the sampler, running alongside, stored one of these first: save the rest one by one
            for d in keep:
                try:
                    with get_session() as s:
                        s.add(new_repo(d, stratum=STRATUM, source=SOURCE, now=now))
                    saved.append(d)
                except IntegrityError:
                    pass
        added += len(saved)
        record([{"repo": d.get("full_name"), "github_id": d.get("github_id"), "source": SOURCE, "hour": hour,
                 "how": how, "stars": d.get("stars"), "added_utc": stamp()} for d in saved])

    batches = [b for b in ([f for f in survivors[i:i + 10] if f.get("github_id") not in known]
                           for i in range(0, len(survivors), 10)) if b]
    await asyncio.gather(*(one(b) for b in batches))
    return added


async def seed_from_probe(gql, known: set[int], hour: int) -> int:
    facts = [f for f in mc.read_jsonl(PROBE / "github.jsonl") if f.get("found")]
    keep = [f for f in facts if survives(f) and f.get("github_id") not in known]
    log(f"census: {len(keep):,} survivors of the M2 sample still to bring in")
    return await store_full(gql, keep, known, hour, "M2 sample")


def waiting() -> int:
    """Repos no judge has looked at yet (the judges' pile). Indexed, so this is instant."""
    return db_query("select count(*) from repos where classified_by is null")[0][0]


async def census_hour(gh, gql, known: set[int], hour: int, target: int, max_pages: int, max_id: int,
                      pile_cap: int = 0) -> dict:
    """Read random pages until `target` repos are added, or the judges' pile reaches `pile_cap` (0 = no cap)."""
    pages_path = OUT / "pages.jsonl"
    read = {p["since"] for p in mc.read_jsonl(pages_path)} | {p["since"] for p in mc.read_jsonl(PROBE / "pages.jsonl")}
    rng = random.Random(f"necromancer-intake-{hour}-{time.time_ns()}")
    seen = kept = added = pages = 0
    while added < target and pages < max_pages:
        since = rng.randint(1, max_id)
        if since in read:
            continue
        items = (await gh.request("GET", "/repositories", params={"since": since})).json()
        pages += 1
        read.add(since)
        mc.append_jsonl(pages_path, [{"since": since, "n": len(items), "hour": hour, "utc": stamp()}])
        node_ids = [it["node_id"] for it in items if it.get("node_id") and not it.get("fork") and it.get("id") not in known]
        seen += len(items)
        facts = await cheap_facts(gql, node_ids)
        survivors = [f for f in facts if survives(f)]
        kept += len(survivors)
        added += await store_full(gql, survivors, known, hour, "random page")
        if pile_cap and pages % 5 == 0 and (pile := waiting()) >= pile_cap:
            log(f"census: {pile:,} repos waiting for a judge, the cap is {pile_cap:,}; the sweep rests until the next hour")
            return {"pages": pages, "listed": seen, "passed_sieve": kept, "added": added, "rested_at_pile": pile}
    return {"pages": pages, "listed": seen, "passed_sieve": kept, "added": added}


# ---------------------------------------------------------------------------
# Sampler repos
# ---------------------------------------------------------------------------

SIEVE_JUDGE = "sieve"
#: Verdicts the sieve may replace: none yet, or Bolt's (being rechecked anyway). Never a person's or Gemini's.
SIEVE_MAY_REPLACE = "(classified_by is null or classified_by like 'local:%' or classified_by like 'nim:%')"


def readme_under_other_name(file_tree: str | None) -> bool:
    """True when the stored file list shows a README the full fetch never asks for (README.MD, ReadMe.md,
    README.rdoc ...): a real README the text column is missing, so not a reason to sieve the repo out."""
    from necromancer.github.graphql_client import README_PATHS

    tried = {p for p in README_PATHS if "/" not in p}
    names = [n.strip().rstrip("/") for n in (file_tree or "").split(",")]
    return any(mc.README_RE.match(n) and n not in tried for n in names if n)


def stored_sieve_hit(row: dict) -> str | None:
    """The census sieve, on a row already fetched (the stored README text has the final say)."""
    if row.get("is_fork"):
        return "fork"
    if row.get("archived"):
        return "archived"
    if row.get("size_kb") == 0:
        return "empty (size 0)"
    if not (row.get("readme") or "").strip() and not readme_under_other_name(row.get("file_tree")):
        return "no README text"
    kind = mc.kind_text_free(row.get("full_name"), row.get("description"), row.get("topics"), row.get("size_kb"))
    return f"kind rule: {kind}" if kind else None


def sieve_sampler(since_sql: str | None = None) -> dict:
    """Run the census sieve on sampler rows (all of them, or those fetched since since_sql).

    A row that fails is kept, so the sampler does not fetch it again, but marked NOTHING_TO_READ by "sieve",
    which keeps it out of every judge queue and off the site. The old verdict fields go to sieved.jsonl first.
    """
    where = f"source = 'sampler' and status != 'NOTHING_TO_READ' and {SIEVE_MAY_REPLACE}"
    params: tuple = ()
    if since_sql:
        where += " and fetched_at >= ?"
        params = (since_sql,)
    cols = ("id", "full_name", "is_fork", "archived", "size_kb", "readme", "file_tree", "description", "topics",
            "status", "classified_by", "reason", "summary")
    rows = [dict(zip(cols, r)) for r in db_query(f"select {', '.join(cols)} from repos where {where}", params)]
    return mark_sieved([(r, rule) for r in rows if (rule := stored_sieve_hit(r))])


def mark_sieved(hits: list[tuple[dict, str]]) -> dict:
    """Mark rows NOTHING_TO_READ by "sieve" (each row dict needs id, full_name, status, classified_by,
    reason, summary), after writing their old verdict fields to sieved.jsonl."""
    counts: dict[str, int] = {}
    if not hits:
        return counts
    mc.append_jsonl(OUT / "sieved.jsonl", [{"id": r["id"], "repo": r["full_name"], "rule": rule,
                                            "utc": stamp(), "before": {k: r[k] for k in
                                            ("status", "classified_by", "reason", "summary")}} for r, rule in hits])
    now = now_utc().strftime("%Y-%m-%d %H:%M:%S.%f")
    for attempt in range(10):
        try:
            con = sqlite3.connect(DB_PATH.as_posix(), timeout=60)
            try:
                with con:
                    for r, rule in hits:
                        con.execute(f"update repos set status = 'NOTHING_TO_READ', classified_by = ?, reason = ?, "
                                    f"summary = null, category = null, audience = null, confidence = null, "
                                    f"analyzed_at = ?, last_error = null where id = ? and {SIEVE_MAY_REPLACE} "
                                    f"and status = ?", (SIEVE_JUDGE, f"sieve: {rule}", now, r["id"], r["status"]))
            finally:
                con.close()
            break
        except sqlite3.OperationalError:
            time.sleep(3 * (attempt + 1))
    else:
        raise RuntimeError("database stayed locked")
    for _, rule in hits:
        key = rule.split(":")[0]
        counts[key] = counts.get(key, 0) + 1
    return counts


def sampler_start(per_cell: int, log_fh) -> tuple[subprocess.Popen, str]:
    """Start the hour's sampler fetch in the background, so it runs while the census does."""
    started_sql = now_utc().strftime("%Y-%m-%d %H:%M:%S")
    cmd = [str(NECROMANCER), "fetch", "--languages", MAIN_LANGUAGES, "--per-cell", str(per_cell)]
    log(f"sampler: necromancer fetch, {per_cell} per cell")
    proc = subprocess.Popen(cmd, cwd=ROOT, stdout=log_fh, stderr=subprocess.STDOUT,
                            env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    return proc, started_sql


def sampler_finish(proc: subprocess.Popen, started_sql: str, per_cell: int, hour: int, timeout: float) -> int:
    """Wait for the sampler fetch, record what it added and sieve it. Returns how many rows it added."""
    try:
        code = proc.wait(timeout=max(timeout, 1))
    except subprocess.TimeoutExpired:
        proc.kill()
        code = proc.wait()
        log("sampler: fetch ran too long and was stopped")
    rows = db_query("select full_name, github_id, stars from repos where source = 'sampler' and fetched_at >= ?",
                    (started_sql,))
    record([{"repo": n, "github_id": g, "source": "sampler", "hour": hour, "how": f"fetch per-cell {per_cell}",
             "stars": st, "added_utc": stamp()} for n, g, st in rows])
    if code != 0:
        log(f"sampler: fetch ended with code {code} (see the log above)")
    sieved = sieve_sampler(started_sql)
    if sieved:
        log(f"sampler: sieve marked {sum(sieved.values())} of {len(rows)} as nothing to read: {sieved}")
    return len(rows)


# ---------------------------------------------------------------------------
# run / status
# ---------------------------------------------------------------------------

async def run_cmd(args) -> int:
    from necromancer.github.client import GitHubClient, RateLimitError, TokenRejectedError
    from necromancer.github.graphql_client import GraphQLClient

    OUT.mkdir(parents=True, exist_ok=True)
    stop = OUT / "STOP"
    if stop.exists():
        stop.unlink()
        log("removed an old STOP file")
    state = load_state()
    if state.get("sampler_per_cell") is None:
        top = db_query("select max(c) from (select count(*) c from repos where source = 'sampler' "
                       "and sample_stratum is not null group by sample_stratum)")[0][0] or 10
        state["sampler_per_cell"] = int(top)
    max_id = int(json.loads((PROBE / "run.json").read_text(encoding="utf-8"))["max_id"])
    keep_awake(True)
    started = time.time()
    log(f"intake for {args.hours} hours: up to {args.census} census repos an hour, resting while {args.pile_cap:,} wait for a judge; sampler step {args.sampler_step}")
    sampler_log = (OUT / "sampler.log").open("a", encoding="utf-8")
    try:
        for k in range(int(args.hours)):
            hour_start = started + k * 3600
            if time.time() < hour_start:
                while time.time() < hour_start:
                    if stop.exists():
                        log("STOP file found")
                        return 0
                    await asyncio.sleep(min(30, hour_start - time.time()))
            if stop.exists():
                log("STOP file found")
                return 0
            hour = state["hours_done"] + 1
            known = {g for (g,) in db_query("select github_id from repos")}
            gh, gql = GitHubClient(), GraphQLClient(min_interval=0.5)
            summary = {"hour": hour, "start_utc": stamp()}
            state["sampler_per_cell"] += args.sampler_step
            sampler, sampler_since = sampler_start(state["sampler_per_cell"], sampler_log)
            try:
                if not state.get("probe_seeded"):
                    summary["m2_sample_added"] = await seed_from_probe(gql, known, hour)
                    state["probe_seeded"] = True
                    save_state(state)
                pile = waiting()
                if args.pile_cap and pile >= args.pile_cap:
                    log(f"census: {pile:,} repos waiting for a judge (cap {args.pile_cap:,}); no sweep this hour")
                    summary["census"] = {"rested_at_pile": pile}
                else:
                    summary["census"] = await census_hour(gh, gql, known, hour, args.census, args.max_pages, max_id,
                                                          args.pile_cap)
            except TokenRejectedError:
                log("GitHub refused the project's token (401). Put a fresh one in .env; stopping.")
                return 2
            except RateLimitError as exc:
                log(f"GitHub rate limit: {exc}; trying again next hour")
            finally:
                await gh.close()
                await gql.close()
            summary["sampler_added"] = sampler_finish(sampler, sampler_since, state["sampler_per_cell"], hour, 3000)
            state["hours_done"] = hour
            save_state(state)
            summary["end_utc"] = stamp()
            mc.append_jsonl(OUT / "hours.jsonl", [summary])
            log(f"hour {hour} done: {json.dumps(summary)}")
    finally:
        sampler_log.close()
        keep_awake(False)
    log("hours reached")
    return 0


def status_cmd(_args) -> int:
    added = mc.read_jsonl(OUT / "added.jsonl")
    if not added:
        print("nothing added yet")
        return 0
    names = [r["repo"] for r in added]
    judged = {}
    for i in range(0, len(names), 500):
        chunk = names[i:i + 500]
        q = ",".join("?" * len(chunk))
        for n, st, by in db_query(f"select full_name, status, classified_by from repos where full_name in ({q})", tuple(chunk)):
            judged[n] = (st, by)
    by_hour: dict[tuple, list] = {}
    for r in added:
        by_hour.setdefault((r["hour"], r["source"]), []).append(r["repo"])
    print("hour  source         added  judged")
    for (h, src), reps in sorted(by_hour.items()):
        done = sum(1 for n in reps if judged.get(n, (None, None))[1])
        print(f"{h:>4}  {src:<13} {len(reps):>6}  {done:>6}")
    print(f"total {len(added):,} added, {sum(1 for n in names if judged.get(n, (None, None))[1]):,} judged")
    return 0


async def readme_backfill() -> dict:
    """Fetch the README again (with the longer name list) for stored census and sampler rows that have no
    README text, then sieve out the ones that still have none, as the census sieve now does at intake."""
    from necromancer.db.models import Repo
    from necromancer.db.session import get_session
    from necromancer.github.graphql_client import GraphQLClient
    from necromancer.github.store import apply_fetched, utcnow

    cols = ("id", "full_name", "status", "classified_by", "reason", "summary", "language")
    rows = [dict(zip(cols, r)) for r in db_query(
        f"select {', '.join(cols)} from repos where source in ('census-trial', 'sampler') "
        f"and status != 'NOTHING_TO_READ' and (readme is null or trim(readme) = '')")]
    log(f"readme backfill: {len(rows):,} rows with no README text")
    gql = GraphQLClient(min_interval=0.5)
    found, still, gone = 0, [], 0
    try:
        for i in range(0, len(rows), 10):
            batch = rows[i:i + 10]
            targets = [(*r["full_name"].split("/", 1), r["language"]) for r in batch]
            results = await gql.fetch_many(targets)
            with get_session() as s:
                for r, data in zip(batch, results):
                    if data and (data.get("readme") or "").strip():
                        repo = s.get(Repo, r["id"])
                        apply_fetched(repo, data, utcnow())
                        found += 1
                    else:
                        gone += data is None
                        still.append(r)
                s.commit()
            if (i // 10) % 20 == 0:
                log(f"readme backfill: {i + len(batch):,}/{len(rows):,}, {found:,} READMEs found")
    finally:
        await gql.close()
    may = [r for r in still if r["classified_by"] is None
           or str(r["classified_by"]).startswith(("local:", "nim:"))]
    marked = mark_sieved([(r, "no README text") for r in may])
    return {"rows": len(rows), "readme_found": found, "still_none": len(still), "gone_from_github": gone,
            "sieved": sum(marked.values()), "kept_other_judge": len(still) - len(may)}


def readme_backfill_cmd(_args) -> int:
    print(json.dumps(asyncio.run(readme_backfill())))
    return 0


def sieve_cmd(_args) -> int:
    counts = sieve_sampler()
    print(f"sieve over all sampler rows: {sum(counts.values())} marked nothing to read {counts}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="bring repos in every hour")
    run.add_argument("--hours", type=float, default=12)
    run.add_argument("--census", type=int, default=500, help="census repos to add each hour (after the sieve)")
    run.add_argument("--pile-cap", type=int, default=20000,
                     help="rest the sweep while this many repos wait for a judge (0 = never rest)")
    run.add_argument("--max-pages", type=int, default=300, help="most pages of GitHub's list to read in an hour")
    run.add_argument("--sampler-step", type=int, default=3, help="extra repos per sampler cell each hour")
    sub.add_parser("status", help="what came in, and how much of it has been judged")
    sub.add_parser("sieve", help="run the census sieve once over every stored sampler row")
    sub.add_parser("readme-backfill", help="fetch missing READMEs again, sieve the rows that still have none")
    args = ap.parse_args()
    if args.cmd == "run":
        return asyncio.run(run_cmd(args))
    if args.cmd == "sieve":
        return sieve_cmd(args)
    if args.cmd == "readme-backfill":
        return readme_backfill_cmd(args)
    return status_cmd(args)


if __name__ == "__main__":
    sys.exit(main())
