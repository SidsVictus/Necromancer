"""Card writer: Gemma 4 E4B writes the one-line sentence on each site card.

The pipeline is the frozen "D2" writer from tools/checks/trial_writer_v3.py, unchanged: a fact note, four
candidate sentences, Gemma's own claim check, code checks, up to three rewrites, and the cleaned GitHub
description as the fallback. On the 20 Dec 2026 blind tests it beat Bolt 39 to 10 (50 site repos) and beat
Gemma 4 E2B on both sweep and star-search repos (100 repos).

What it writes: repos.summary, the field the card shows as its sentence (export/shape.py epitaph). A
fallback writes nothing new: the summary is cleared, so the card shows the cleaned description itself.
Every old summary is backed up first to data/trial/card_writer/previous.jsonl, and each written sentence is
logged to written.jsonl, which is also how a later run knows a repo is done.

Order: the daily picks from today on first, then the rest of the site pool, best quality score first.

    python tools/checks/card_writer.py status                 # how many site repos have a Gemma sentence
    python tools/checks/card_writer.py run --picks            # only the daily picks from today on
    python tools/checks/card_writer.py run --limit 200        # picks first, then the pool, at most 200
    python tools/checks/card_writer.py run --minutes 30       # stop after about 30 minutes

It runs on the GPU (llama-server on port 8091), one repo at a time, and stops the server at the end, also
on an error. A file named STOP in data/trial/card_writer/ stops it between repos.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
import zlib
import urllib.error
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "src"))

import trial_writer_v3 as writer  # noqa: E402

MODEL = "e4b_q4"
VARIANT = "D2"
DB = ROOT / "data" / "necromancer.db"
OUT = ROOT / "data" / "trial" / "card_writer"
WRITTEN = OUT / "written.jsonl"
PREVIOUS = OUT / "previous.jsonl"
STOP = OUT / "STOP"
SHOWN = ("MAINTAINED", "COMPLETE")
#: Judges whose verdicts never reach the site (settings.public_hidden_judges).
HIDDEN_PREFIXES = ("nim:", "legacy")
#: Percent of site repos whose sentence Kaggle writes (card_writer_kaggle.py); Google writes the rest
#: (card_writer_cloud.py). Each repo's lane comes from its name alone, so it never changes and the two never overlap.
KAGGLE_SHARE = 50


def lane(full_name: str) -> str:
    """kaggle or google: which hosted writer owns this repo's sentence."""
    return "kaggle" if zlib.crc32(full_name.lower().encode("utf-8")) % 100 < KAGGLE_SHARE else "google"


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(write: bool = False) -> sqlite3.Connection:
    uri = f"file:{DB.as_posix()}" + ("" if write else "?mode=ro")
    con = sqlite3.connect(uri, uri=True, timeout=60)
    con.execute("pragma busy_timeout = 60000")
    return con


def site_condition(t: str = "") -> str:
    """SQL for repos the site may show (export/shape.py eligible_filter); t is a table prefix such as "r."."""
    hidden = " and ".join(f"coalesce({t}classified_by, '') not like '{p}%'" for p in HIDDEN_PREFIXES)
    return f"{t}status in {SHOWN} and coalesce({t}archived, 0) = 0 and {hidden}"


def written() -> dict[str, str]:
    """{full_name lower: sentence written} for every sentence this tool wrote."""
    out = {}
    if WRITTEN.exists():
        for line in WRITTEN.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                out[r["full_name"].lower()] = r["summary"]
    return out


def done(con, done_map: dict[str, str]) -> set[str]:
    """Repos whose summary is still the one this tool wrote (a fallback counts when the summary is empty)."""
    keep = set()
    for name, summary in con.execute(f"select full_name, coalesce(summary, '') from repos where {site_condition()}"):
        k = name.lower()
        if k in done_map and (done_map[k] or "") == summary:
            keep.add(k)
    return keep


def todo(con, picks_only: bool) -> list[str]:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    picks = [n for (n,) in con.execute(
        f"select r.full_name from daily_feed f join repos r on r.id = f.repo_id "
        f"where date(f.date) >= ? and {site_condition('r.')} "
        f"order by f.date, f.rank", (today,))]
    names = list(dict.fromkeys(picks))
    if not picks_only:
        names += [n for (n,) in con.execute(
            f"select full_name from repos where {site_condition()} order by coalesce(quality_score, 0) desc")
                  if n not in names]
    finished = done(con, written())
    return [n for n in names if n.lower() not in finished]


def save(name: str, rec: dict) -> str:
    """Write one sentence (or clear the summary on a fallback). Returns written, cleared or gone."""
    new = None if rec["source"].startswith("fallback") else rec["sentence"].strip()
    for attempt in range(10):
        try:
            con = connect(write=True)
            try:
                row = con.execute(f"select id, summary from repos where full_name = ? and {site_condition()}",
                                  (name,)).fetchone()
                if row is None:
                    return "gone"
                with PREVIOUS.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"id": row[0], "full_name": name, "utc": utcnow(), "summary": row[1]},
                                        ensure_ascii=False) + "\n")
                con.execute("update repos set summary = ? where id = ?", (new, row[0]))
                con.commit()
            finally:
                con.close()
            break
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) or attempt == 9:
                raise
            time.sleep(3 + attempt * 2)
    with WRITTEN.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"full_name": name, "utc": utcnow(), "summary": new or "", "sentence": rec["sentence"],
                             "source": rec["source"], "model": MODEL, "variant": VARIANT,
                             "wall_s": rec["wall_s"]}, ensure_ascii=False) + "\n")
    return "written" if new else "cleared"


def cmd_status(_args) -> int:
    con = connect()
    total = con.execute(f"select count(*) from repos where {site_condition()}").fetchone()[0]
    have = len(done(con, written()))
    left_picks = len(todo(con, True))
    print(f"site pool {total:,}; with a Gemma sentence {have:,}; daily picks still to write {left_picks}")
    return 0


def cmd_run(args) -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    con = connect()
    names = todo(con, args.picks)
    con.close()
    if args.limit:
        names = names[:args.limit]
    if not names:
        print("nothing to write")
        return 0
    print(f"{len(names)} repos to write with Gemma 4 E4B ({VARIANT})", flush=True)
    proc = writer.start_server(MODEL, OUT / "server.log")
    t_end = time.time() + args.minutes * 60 if args.minutes else None
    n = {"written": 0, "cleared": 0, "gone": 0, "failed": 0}
    errors = 0
    try:
        for i, name in enumerate(names, 1):
            if STOP.exists():
                print("STOP file found; stopping", flush=True)
                break
            if t_end and time.time() > t_end:
                print("time limit reached; stopping", flush=True)
                break
            con = connect()
            r = writer._row(con, name)
            con.close()
            if r is None:
                n["gone"] += 1
                continue
            try:
                rec = writer.pipeline(writer.Caller(MODEL), r, VARIANT)
                errors = 0
            except (urllib.error.URLError, OSError, TimeoutError, KeyError, ValueError) as exc:
                n["failed"] += 1
                errors += 1
                print(f"{name}: failed ({exc})", flush=True)
                if errors >= 3:
                    print("3 failures in a row; stopping", flush=True)
                    break
                continue
            n[save(name, rec)] += 1
            print(f"[{i}/{len(names)}] {rec['wall_s']:5.1f} s {name}: {rec['sentence']}", flush=True)
    finally:
        writer.w.stop_server(proc)
    print(", ".join(f"{k} {v}" for k, v in n.items()), flush=True)
    return 0


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="how many site repos have a Gemma sentence")
    r = sub.add_parser("run", help="write card sentences on the GPU")
    r.add_argument("--picks", action="store_true", help="only the daily picks from today on")
    r.add_argument("--limit", type=int, default=0, help="at most this many repos (0 = all)")
    r.add_argument("--minutes", type=float, default=0, help="stop after about this many minutes (0 = no limit)")
    args = ap.parse_args(argv)
    return {"status": cmd_status, "run": cmd_run}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
