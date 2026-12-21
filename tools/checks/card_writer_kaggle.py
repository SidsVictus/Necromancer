"""Card writer on Kaggle's free GPUs: the laptop's Gemma pipeline (E4B Q4_0, D2), run on Kaggle instead.

    python tools/checks/card_writer_kaggle.py push --n 40 --hours 1   # a batch of site repos still without a sentence
    python tools/checks/card_writer_kaggle.py status                  # is the Kaggle run still going?
    python tools/checks/card_writer_kaggle.py pull                    # save its sentences to the database

Each site repo belongs to one lane, Kaggle or Google, by its name (card_writer.lane, KAGGLE_SHARE), so the
two writers never touch the same repo and both write into the same database. push takes the next repos in
Kaggle's lane that still have no sentence, packs them with the writer's code into a private dataset, and
starts the private Kaggle script tools/kaggle/run_writer.py with GPU T4 x2. The batch out is recorded in
data/trial/card_writer_kaggle/reserved.json until pull, which downloads written.jsonl, saves each sentence
like the local writer does (model e4b_q4_kaggle) and skips any repo already written. Repos the run did not
reach are simply sent again in the next batch.

Needs Kaggle's command-line tool and the account's token, which only the Kaggle tool reads (never this script).
Free Kaggle GPU time is about 30 hours a week; a session ends after 12 hours, so --hours stays at 9 or less.
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import card_writer as cw  # noqa: E402
import trial_writer_v3 as writer  # noqa: E402

DATA = ROOT / "data" / "trial" / "card_writer_kaggle"
RESERVED = DATA / "reserved.json"
DATASET = "necromancer-card-batch"
KERNEL = "necromancer-card-writer"
MODEL = "e4b_q4_kaggle"


def kaggle(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    return subprocess.run([sys.executable, "-m", "kaggle", *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env)


def say(proc: subprocess.CompletedProcess) -> None:
    text = (proc.stdout + proc.stderr).strip()
    if text:
        print("  " + text.replace("\n", "\n  "))


def kaggle_user() -> str:
    from kaggle.api.kaggle_api_extended import KaggleApi

    api = KaggleApi()
    api.authenticate()
    return api.config_values["username"]


def reserved() -> dict:
    return json.loads(RESERVED.read_text(encoding="utf-8")) if RESERVED.exists() else {}


def cmd_push(args) -> int:
    if RESERVED.exists() and not args.force:
        print(f"batch {reserved().get('batch_id')} is still out; run pull first (or push --force)")
        return 1
    if not 0 < args.hours <= 9:
        print("--hours must be between 0 and 9 (a Kaggle session ends after 12 hours)")
        return 1
    con = cw.connect()
    names = cw.todo(con, False)
    mine = [n for n in names if cw.lane(n) == "kaggle"]
    batch = mine[:args.n]
    if not batch:
        con.close()
        print(f"nothing to send: no repo in Kaggle's lane still needs a sentence ({len(names)} in Google's)")
        return 0
    rows = [r for r in (writer._row(con, n) for n in batch) if r is not None]
    con.close()

    user = kaggle_user()
    batch_id = datetime.now().strftime("%Y%m%d_%H%M")
    up, kern = DATA / "upload", DATA / "kernel"
    for d in (up, kern):
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True)
    with gzip.open(up / "rows.jsonl.gz", "wt", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    for f in ("trial_writer_v3.py", "trial_writer_test.py"):
        shutil.copy(Path(__file__).resolve().parent / f, up / f)
    (up / "batch.json").write_text(json.dumps({"batch_id": batch_id, "hours": args.hours, "n": len(rows)}),
                                   encoding="utf-8")
    (up / "dataset-metadata.json").write_text(json.dumps(
        {"title": DATASET, "id": f"{user}/{DATASET}", "licenses": [{"name": "other"}]}), encoding="utf-8")
    shutil.copy(ROOT / "tools" / "kaggle" / "run_writer.py", kern / "run_writer.py")
    (kern / "kernel-metadata.json").write_text(json.dumps({
        "id": f"{user}/{KERNEL}", "title": KERNEL, "code_file": "run_writer.py", "language": "python",
        "kernel_type": "script", "is_private": True, "enable_gpu": True, "enable_tpu": False,
        "enable_internet": True, "keywords": ["gpu"], "dataset_sources": [f"{user}/{DATASET}"],
        "kernel_sources": [], "competition_sources": [], "model_sources": [], "machine_shape": "NvidiaTeslaT4"},
        indent=2), encoding="utf-8")
    mb = (up / "rows.jsonl.gz").stat().st_size / 1e6
    print(f"batch {batch_id}: {len(rows):,} repos ({mb:.1f} MB), up to {args.hours} h on Kaggle")

    ds = f"{user}/{DATASET}"
    exists = "ready" in kaggle("datasets", "status", ds).stdout.lower()
    print(f"{'updating' if exists else 'creating'} private dataset {ds}")
    proc = kaggle("datasets", "version", "-p", str(up), "-m", f"batch {batch_id}") if exists \
        else kaggle("datasets", "create", "-p", str(up))
    say(proc)
    if proc.returncode:
        return 1
    state = ""
    for _ in range(60):
        time.sleep(10)
        state = kaggle("datasets", "status", ds).stdout.strip().lower()
        if "ready" in state:
            break
    else:
        print(f"dataset not ready after 10 minutes (last status: {state}); nothing reserved, run push again")
        return 1
    DATA.mkdir(parents=True, exist_ok=True)
    RESERVED.write_text(json.dumps({"batch_id": batch_id, "pushed": cw.utcnow(), "hours": args.hours,
                                    "names": [r["full_name"] for r in rows]}), encoding="utf-8")
    print("dataset ready; starting the private Kaggle script with GPU T4 x2")
    proc = kaggle("kernels", "push", "-p", str(kern))
    say(proc)
    if proc.returncode:
        RESERVED.unlink()
        print("push failed; reservation removed")
    return proc.returncode


def cmd_status(_args) -> int:
    proc = kaggle("kernels", "status", f"{kaggle_user()}/{KERNEL}")
    say(proc)
    res = reserved()
    if res:
        print(f"  batch {res['batch_id']}: {len(res['names']):,} repos reserved since {res['pushed']}")
    return proc.returncode


def cmd_pull(args) -> int:
    res = reserved()
    if not res:
        print("no batch is out")
        return 0
    state = kaggle("kernels", "status", f"{kaggle_user()}/{KERNEL}").stdout.lower()
    if ("running" in state or "queued" in state) and not args.force:
        print(f"the Kaggle run is still going ({state.strip()}); pull when it is done (or pull --force)")
        return 1
    dest = DATA / f"out_{res['batch_id']}"
    dest.mkdir(parents=True, exist_ok=True)
    proc = kaggle("kernels", "output", f"{kaggle_user()}/{KERNEL}", "-p", str(dest), "-o")
    if proc.returncode:
        say(proc)
        return 1
    out = dest / "written.jsonl"
    if not out.exists():
        print(f"no written.jsonl in the output; see the log in {dest}")
        say(proc)
        return 1
    want = {n.lower() for n in res["names"]}
    recs = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines() if x.strip()]
    con = cw.connect()
    finished = cw.done(con, cw.written())
    con.close()
    n = {"written": 0, "cleared": 0, "gone": 0, "failed": 0, "already written": 0}
    cw.MODEL, cw.VARIANT = MODEL, "D2"
    for rec in recs:
        k = rec["full_name"].lower()
        if k not in want:
            continue
        if "error" in rec:
            n["failed"] += 1
            continue
        if k in finished:
            n["already written"] += 1
            continue
        n[cw.save(rec["full_name"], rec)] += 1
    summary = dest / "summary.json"
    if summary.exists():
        s = json.loads(summary.read_text(encoding="utf-8"))
        print(f"Kaggle run: {s['done']:,} written in {s['run_s'] / 3600:.1f} h ({s['repos_per_hour']:,} an hour, "
              f"setup {s['setup_s']} s), {s['failed']} failed, {s['left']} not reached; GPUs {s['gpus']}")
    print(", ".join(f"{k} {v}" for k, v in n.items()))
    RESERVED.unlink()
    print("batch closed; repos not reached go in the next batch")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("push")
    p.add_argument("--n", type=int, default=40)
    p.add_argument("--hours", type=float, default=1.0)
    p.add_argument("--force", action="store_true")
    sub.add_parser("status")
    q = sub.add_parser("pull")
    q.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)
    return {"push": cmd_push, "status": cmd_status, "pull": cmd_pull}[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
