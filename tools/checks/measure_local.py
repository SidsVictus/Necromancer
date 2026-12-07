"""How fast, and how close to NVIDIA's hosted copy, Bolt runs on this machine.

    python tools/checks/measure_local.py                     # 200 repos, 4 at a time
    python tools/checks/measure_local.py --n 400 --concurrency 2 --name local-2slots

Needs the local server running (tools/local/start_bolt.cmd). Sends real v3 prompts for repos
that NVIDIA's hosted Bolt already answered in the day run, so every local verdict can be set
against the hosted one. Measures repos an hour (wall clock), seconds per answer, how many
answers were usable, the peak GPU memory, and how often the two copies agree.
Writes data/throughput/NAME/local.json and local_answers.jsonl.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

HOSTED = "nemotron-3.5-bolt-e4b"


def gpu_used_mib() -> int | None:
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10).stdout
        return int(out.strip().splitlines()[0])
    except Exception:  # noqa: BLE001
        return None


def hosted_answers(day: Path) -> dict[str, dict]:
    import measure_throughput as mt

    out = {}
    for row in mt.load_jsonl(day / "answers.jsonl"):
        if HOSTED in str(row.get("model")) and row.get("usable") in (True, "True"):
            out[row["repo"]] = row
    return out


async def main_async(args) -> int:
    import measure_throughput as mt
    from necromancer.agents import providers as P

    order, prompts = mt.load_prompts()
    hosted = hosted_answers(ROOT / "data" / "throughput" / args.day)
    pool = [r for r in order if r in hosted] or order
    step = max(len(pool) // args.n, 1)
    chosen = pool[::step][:args.n]
    print(f"{len(chosen)} repos; {len(hosted):,} have a hosted Bolt answer to compare with")

    prov = P.build_provider(P.load_provider_config("local", model=args.model))
    out_dir = ROOT / "data" / "throughput" / args.name
    out_dir.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    peak = [gpu_used_mib() or 0]
    try:
        for repo in pool[-2:]:                       # warm-up, not counted
            await mt.ask(prov, prompts[repo])
        sem = asyncio.Semaphore(args.concurrency)

        async def one(repo: str):
            async with sem:
                t = time.monotonic()
                res = await mt.ask(prov, prompts[repo])
                res.update(repo=repo, seconds=round(time.monotonic() - t, 2))
                rows.append(res)
                if len(rows) % 20 == 0:
                    print(f"  {len(rows)}/{len(chosen)}", flush=True)

        async def watch_gpu():
            while True:
                peak[0] = max(peak[0], gpu_used_mib() or 0)
                await asyncio.sleep(2)

        watcher = asyncio.create_task(watch_gpu())
        started = time.monotonic()
        await asyncio.gather(*(one(r) for r in chosen))
        wall = time.monotonic() - started
        watcher.cancel()
    finally:
        await prov.close()

    usable = [r for r in rows if r.get("kind") == "usable"]
    both = [r for r in usable if r["repo"] in hosted]
    same = sum(1 for r in both if r.get("status") == hosted[r["repo"]].get("status"))
    same_kind = sum(1 for r in both if (r.get("akind") or "") == (hosted[r["repo"]].get("kind") or ""))
    summary = {
        "measured_at": time.strftime("%Y-%m-%d %H:%M:%S %z"), "model": args.model,
        "concurrency": args.concurrency, "asked": len(rows), "usable": len(usable),
        "wall_seconds": round(wall, 1), "repos_per_hour": round(len(usable) / wall * 3600),
        "repos_per_day": round(len(usable) / wall * 86400),
        "seconds_per_answer_median": statistics.median(r["seconds"] for r in rows) if rows else None,
        "peak_gpu_mib": peak[0],
        "compared_with_hosted": len(both),
        "same_verdict_share": round(same / len(both), 3) if both else None,
        "same_kind_share": round(same_kind / len(both), 3) if both else None,
        "problems": sorted({str(r.get("problem")) for r in rows if r.get("kind") != "usable"})[:10],
    }
    with (out_dir / "local_answers.jsonl").open("w", encoding="utf-8") as fh:
        for r in rows:
            h = hosted.get(r["repo"]) or {}
            fh.write(json.dumps({**r, "hosted_status": h.get("status"), "hosted_kind": h.get("kind")}) + "\n")
    (out_dir / "local.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    for k, v in summary.items():
        print(f"{k}: {v}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--model", default="nemotron-bolt")
    ap.add_argument("--day", default="day1", help="the day run whose hosted Bolt answers to compare with")
    ap.add_argument("--name", default="local")
    return asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
