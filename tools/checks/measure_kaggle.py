"""Bolt on Kaggle's free GPUs (T4 x2): the laptop's speed test, run there.

    python tools/checks/measure_kaggle.py prepare      # the same 200 requests measure_local sent
    python tools/checks/measure_kaggle.py push         # private dataset + private script, GPU on
    python tools/checks/measure_kaggle.py status
    python tools/checks/measure_kaggle.py fetch        # download the answers and score them here

Needs Kaggle's command-line tool (pip install kaggle) and the account's token in
~/.kaggle/access_token; the token is never read or printed here, the Kaggle tool handles it.
The Kaggle side is tools/kaggle/run_bolt.py. Everything put on Kaggle is private to the account.
Scoring replays each stored reply through measure_throughput.ask, so a Kaggle answer counts as
usable exactly when a laptop answer would. Writes data/throughput/kaggle/.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import statistics
import subprocess
import sys
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

DATA = ROOT / "data" / "throughput" / "kaggle"
DATASET = "necromancer-bolt-requests"
KERNEL = "necromancer-bolt-speed"
SHOW = {"MAINTAINED", "COMPLETE"}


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


def chosen_requests(n: int, day: str) -> tuple[list[str], list[str], dict[str, str]]:
    """The exact repos measure_local picks, and its two warm-up repos."""
    import measure_local as ml
    import measure_throughput as mt

    order, prompts = mt.load_prompts()
    hosted = ml.hosted_answers(ROOT / "data" / "throughput" / day)
    pool = [r for r in order if r in hosted] or order
    step = max(len(pool) // n, 1)
    return pool[-2:], pool[::step][:n], prompts


def cmd_prepare(args) -> int:
    from necromancer.agents import providers as P

    warm, chosen, prompts = chosen_requests(args.n, args.day)
    prov = P.build_provider(P.load_provider_config("local", model="nemotron-bolt"))
    user = kaggle_user()
    up, kern = DATA / "upload", DATA / "kernel"
    up.mkdir(parents=True, exist_ok=True)
    kern.mkdir(parents=True, exist_ok=True)
    with (up / "requests.jsonl").open("w", encoding="utf-8") as fh:
        for repo, is_warm in [(r, True) for r in warm] + [(r, False) for r in chosen]:
            fh.write(json.dumps({"repo": repo, "warmup": is_warm, "payload": prov._payload(prompts[repo])}) + "\n")
    asyncio.run(prov.close())
    (up / "dataset-metadata.json").write_text(json.dumps(
        {"title": DATASET, "id": f"{user}/{DATASET}", "licenses": [{"name": "unknown"}]}, indent=1), encoding="utf-8")
    shutil.copy(ROOT / "tools" / "kaggle" / "run_bolt.py", kern / "run_bolt.py")
    (kern / "kernel-metadata.json").write_text(json.dumps({
        "id": f"{user}/{KERNEL}", "title": KERNEL, "code_file": "run_bolt.py", "language": "python",
        "kernel_type": "script", "is_private": True, "enable_gpu": True, "enable_internet": True,
        "machine_shape": "NvidiaTeslaT4", "dataset_sources": [f"{user}/{DATASET}"],
        "competition_sources": [], "kernel_sources": [], "model_sources": []}, indent=1), encoding="utf-8")
    print(f"{len(chosen)} requests plus {len(warm)} warm-ups in {up}; script in {kern}")
    return 0


def cmd_push(args) -> int:
    up, kern = DATA / "upload", DATA / "kernel"
    ds = json.loads((up / "dataset-metadata.json").read_text(encoding="utf-8"))["id"]
    exists = "ready" in kaggle("datasets", "status", ds).stdout.lower()
    if exists and not args.new_data:
        print(f"private dataset {ds} already there; keeping it (--new-data uploads again)")
    else:
        print(f"{'updating' if exists else 'creating'} private dataset {ds}")
        say(kaggle("datasets", "version", "-p", str(up), "-m", "new requests") if exists
            else kaggle("datasets", "create", "-p", str(up)))
    for _ in range(60):
        state = kaggle("datasets", "status", ds).stdout.strip().lower()
        if "ready" in state:
            break
        time.sleep(10)
    else:
        print(f"dataset not ready after 10 minutes (last status: {state}); run push again later")
        return 1
    print("dataset ready; pushing the private script with GPU T4 x2")
    proc = kaggle("kernels", "push", "-p", str(kern))
    say(proc)
    return proc.returncode


def cmd_status(args) -> int:
    kid = json.loads((DATA / "kernel" / "kernel-metadata.json").read_text(encoding="utf-8"))["id"]
    proc = kaggle("kernels", "status", kid)
    say(proc)
    return proc.returncode


async def score(rows: list[dict]) -> list[dict]:
    import httpx

    import measure_throughput as mt
    from necromancer.agents import providers as P

    prov = P.build_provider(P.load_provider_config("local", model="nemotron-bolt"))
    reply: dict = {}

    async def post(path, json=None):  # noqa: A002  (same signature as httpx's)
        return reply["resp"]

    fake = types.SimpleNamespace(client=types.SimpleNamespace(post=post), _path=prov._path,
                                 _payload=lambda prompt: {}, _read=prov._read)
    out = []
    try:
        for row in rows:
            if row.get("http") is None:
                res = {"kind": row.get("error") or "neterr", "problem": row.get("detail")}
            else:
                reply["resp"] = httpx.Response(row["http"], content=(row.get("body") or "").encode("utf-8"))
                res = await mt.ask(fake, "")
            res.update(repo=row["repo"], seconds=row["seconds"], gpu=row.get("gpu"))
            out.append(res)
    finally:
        await prov.close()
    return out


def summarise(rnd: dict, rows: list[dict], hosted: dict) -> dict:
    usable = [r for r in rows if r.get("kind") == "usable"]
    both = [r for r in usable if r["repo"] in hosted]
    wall = rnd["wall_seconds"]

    def share(test) -> float | None:
        return round(sum(1 for r in both if test(r, hosted[r["repo"]])) / len(both), 3) if both else None

    return {
        "round": rnd["name"], "concurrency": rnd["concurrency"], "slots_per_gpu": rnd["slots_per_gpu"],
        "asked": len(rows), "usable": len(usable), "wall_seconds": wall,
        "repos_per_hour": round(len(usable) / wall * 3600) if wall else None,
        "repos_per_day": round(len(usable) / wall * 86400) if wall else None,
        "seconds_per_answer_median": statistics.median(r["seconds"] for r in rows) if rows else None,
        "peak_gpu_mib": rnd.get("peak_gpu_mib"), "server_load_seconds": rnd.get("load_seconds"),
        "compared_with_hosted": len(both),
        "same_show_or_hide_share": share(lambda a, h: (a.get("status") in SHOW) == (h.get("status") in SHOW)),
        "same_verdict_share": share(lambda a, h: a.get("status") == h.get("status")),
        "same_kind_share": share(lambda a, h: (a.get("akind") or "") == (h.get("kind") or "")),
        "problems": sorted({str(r.get("problem")) for r in rows if r.get("kind") != "usable"})[:10],
    }


def cmd_fetch(args) -> int:
    import measure_local as ml
    import measure_throughput as mt

    kid = json.loads((DATA / "kernel" / "kernel-metadata.json").read_text(encoding="utf-8"))["id"]
    out = DATA / "output"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    say(kaggle("kernels", "output", kid, "-p", str(out)))
    meta_path = out / "meta.json"
    if not meta_path.exists():
        print(f"no meta.json came back; the run may still be going (status) or failed: see the log in {out}")
        return 1
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    print(f"Kaggle GPUs: {meta.get('gpus')}")
    if meta.get("error"):
        print(f"the Kaggle run stopped early: {meta['error']}")
    hosted = ml.hosted_answers(ROOT / "data" / "throughput" / args.day)
    summaries = []
    for rnd in meta.get("rounds", []):
        rows = asyncio.run(score(mt.load_jsonl(out / f"round_{rnd['name']}.jsonl")))
        summaries.append(summarise(rnd, rows, hosted))
        with (out / f"scored_{rnd['name']}.jsonl").open("w", encoding="utf-8") as fh:
            for r in rows:
                h = hosted.get(r["repo"]) or {}
                fh.write(json.dumps({**r, "hosted_status": h.get("status"), "hosted_kind": h.get("kind")}) + "\n")
    result = {"measured_at": meta.get("started"), "gpus": meta.get("gpus"), "error": meta.get("error"),
              "rounds": summaries}
    (DATA / "kaggle.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    for s in summaries:
        print(f"\nround {s['round']} ({s['concurrency']} at once over 2 GPUs)")
        for k, v in s.items():
            print(f"  {k}: {v}")
    for name in ("local", "local8"):
        p = ROOT / "data" / "throughput" / name / "local.json"
        if p.exists():
            lap = json.loads(p.read_text(encoding="utf-8"))
            print(f"\nlaptop ({name}, {lap['concurrency']} at once): {lap['repos_per_hour']} repos an hour, "
                  f"median {lap['seconds_per_answer_median']} s, peak {lap['peak_gpu_mib']} MiB")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--n", type=int, default=200)
    p.add_argument("--day", default="day1")
    p = sub.add_parser("push")
    p.add_argument("--new-data", action="store_true", help="upload the requests again after a new prepare")
    sub.add_parser("status")
    p = sub.add_parser("fetch")
    p.add_argument("--day", default="day1")
    args = ap.parse_args()
    return {"prepare": cmd_prepare, "push": cmd_push, "status": cmd_status, "fetch": cmd_fetch}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
