"""Measure which hosted models actually answer, how fast, and whether the answer is usable.

A provider's model list says what is offered. This says what works right now:
it sends real Archivist prompts and records, for every call, whether it came
back, how long it took, whether it was valid JSON with a verdict, and what the
error was when it was not.

    python tools/checks/probe_models.py list
    python tools/checks/probe_models.py run --rounds 3 --gap 480 --out probe.json
    python tools/checks/probe_models.py run --only groq --models groq=openai/gpt-oss-120b
    python tools/checks/probe_models.py report probe.json

Keys come from the project's own settings and are never printed. Nothing is
written to the database. Each call is a single try with no retry, because a
retry would hide exactly what this is measuring.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

import httpx  # noqa: E402

from necromancer.agents import providers as P  # noqa: E402
from necromancer.agents.archivist import Archivist, parse_answer  # noqa: E402
from necromancer.utils.json_extract import extract_json_object  # noqa: E402

# Seconds between calls to one provider, so the probe does not trip the
# provider's own per-minute limit and then report that as unreliability.
GAPS = {"groq": 24.0, "gemini": 13.0, "cerebras": 13.0, "nim": 2.0}
TIMEOUT = 60.0
PROVIDERS = ("nim", "groq", "gemini", "cerebras")


def config(name: str, model: str | None = None) -> P.ProviderConfig:
    return P.load_provider_config(name, model=model)


async def list_models(name: str) -> list[str]:
    """Model ids this key can see, straight from the provider."""
    cfg = config(name)
    if not cfg.has_key:
        return []
    async with httpx.AsyncClient(timeout=30) as client:
        if cfg.kind == "gemini":
            r = await client.get(cfg.base_url + "/models", params={"pageSize": 200},
                                 headers={"x-goog-api-key": cfg.api_key})
            r.raise_for_status()
            return sorted(m["name"].split("/", 1)[-1] for m in r.json().get("models", [])
                          if "generateContent" in (m.get("supportedGenerationMethods") or []))
        r = await client.get(cfg.base_url + "/models", headers={"Authorization": f"Bearer {cfg.api_key}"})
        r.raise_for_status()
        return sorted(m["id"] for m in r.json().get("data", []))


def prompts(count: int) -> list[tuple[str, str]]:
    """Real Archivist prompts for a fixed, mixed handful of repos."""
    from sqlalchemy import select

    from necromancer.db.models import Repo
    from necromancer.db.session import get_session

    out = []
    arch = Archivist(provider=None)  # only used to format the prompt
    with get_session() as s:
        picked = []
        for status in ("MAINTAINED", "ABANDONED", "UNKNOWN", "COMPLETE", "MAINTAINED", "UNKNOWN"):
            row = s.execute(
                select(Repo).where(Repo.status == status, Repo.readme.is_not(None), Repo.id.not_in(picked or [0]))
                .order_by(Repo.id).limit(1)
            ).scalar_one_or_none()
            if row is not None:
                picked.append(row.id)
                out.append((row.full_name, arch._format_prompt(row)))
            if len(out) >= count:
                break
    return out


def classify_error(exc: BaseException) -> tuple[str, int | None, str]:
    if isinstance(exc, asyncio.TimeoutError):
        return "timeout", None, f"no answer in {TIMEOUT:.0f}s"
    if isinstance(exc, P.ProviderError):
        status = exc.status
        kind = ("rate-limited" if status == 429 else "auth" if status in (401, 403) else
                "payment" if status == 402 else "not-found" if status == 404 else
                "server-error" if status and status >= 500 else "error")
        return kind, status, str(exc.args[0])[:160]
    if isinstance(exc, (httpx.TimeoutException,)):
        return "timeout", None, type(exc).__name__
    return "error", None, f"{type(exc).__name__}: {str(exc)[:120]}"


async def one_call(provider, prompt: str) -> dict:
    started = time.monotonic()
    try:
        done = await asyncio.wait_for(provider.complete_once(prompt), TIMEOUT)
    except BaseException as exc:  # noqa: BLE001 - every failure is a data point
        if isinstance(exc, (KeyboardInterrupt, asyncio.CancelledError)):
            raise
        kind, status, message = classify_error(exc)
        return {"ok": False, "kind": kind, "status": status, "message": message,
                "seconds": round(time.monotonic() - started, 2)}
    seconds = round(time.monotonic() - started, 2)
    text = (done.text or "").strip()
    if not text:
        return {"ok": False, "kind": "empty", "status": 200, "seconds": seconds,
                "message": f"empty answer (finish: {done.finish_reason})"}
    try:
        data = extract_json_object(text, prefer_keys=("status", "verdict"))
        status, problem, extra = parse_answer(data)
        reason = problem or (extra or {}).get("reason")
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "kind": "bad-json", "status": 200, "seconds": seconds,
                "message": f"{type(exc).__name__}: {str(exc)[:100]}", "text": text[:300]}
    verdict = getattr(status, "value", str(status))
    if verdict == "UNKNOWN":
        return {"ok": False, "kind": "no-verdict", "status": 200, "seconds": seconds,
                "message": (reason or "")[:160], "text": text[:300]}
    return {"ok": True, "kind": "ok", "status": 200, "seconds": seconds, "verdict": verdict,
            "reason": (reason or "")[:300], "summary": str((extra or {}).get("summary") or "")[:200],
            "tokens": done.tokens}


async def probe_provider(name: str, models: list[str], items, rounds: int, gap: float, log) -> list[dict]:
    rows = []
    pause = GAPS.get(name, 3.0)
    for rnd in range(1, rounds + 1):
        round_started = time.monotonic()
        for model in models:
            provider = P.build_provider(config(name, model))
            misses = 0
            try:
                for repo, prompt in items:
                    result = await one_call(provider, prompt)
                    result.update(provider=name, model=model, round=rnd, repo=repo,
                                  at=time.strftime("%H:%M:%S"))
                    rows.append(result)
                    log(result)
                    misses = 0 if result["ok"] else misses + 1
                    await asyncio.sleep(pause)
                    # Bad key, no money, or no such model: asking again changes nothing.
                    if result["kind"] in ("auth", "payment", "not-found"):
                        break
                    if misses >= 2:
                        break
            finally:
                await provider.close()
        if rnd < rounds:
            await asyncio.sleep(max(0.0, gap - (time.monotonic() - round_started)))
    return rows


def summarise(rows: list[dict]) -> list[dict]:
    groups: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        groups.setdefault((r["provider"], r["model"]), []).append(r)
    out = []
    for (provider, model), rs in groups.items():
        good = [r for r in rs if r["ok"]]
        answered = [r for r in rs if r["status"] == 200]
        times = sorted(r["seconds"] for r in good)
        kinds: dict[str, int] = {}
        for r in rs:
            if not r["ok"]:
                kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
        out.append({
            "provider": provider, "model": model, "calls": len(rs), "usable": len(good),
            "usable_rate": round(len(good) / len(rs), 2), "answered": len(answered),
            "median_s": round(statistics.median(times), 1) if times else None,
            "slowest_s": round(times[-1], 1) if times else None,
            "rounds_with_success": len({r["round"] for r in good}), "rounds": len({r["round"] for r in rs}),
            "failures": kinds,
            "verdicts": {r["repo"]: sorted({x["verdict"] for x in good if x["repo"] == r["repo"]}) for r in good},
        })
    out.sort(key=lambda s: (-s["usable_rate"], s["median_s"] or 1e9))
    return out


def print_report(rows: list[dict]) -> None:
    print(f"{'provider:model':58} {'usable':>9} {'median':>7} {'slowest':>8}  failures")
    for s in summarise(rows):
        fails = ", ".join(f"{k} x{v}" for k, v in sorted(s["failures"].items())) or "none"
        med = f"{s['median_s']}s" if s["median_s"] is not None else "n/a"
        slow = f"{s['slowest_s']}s" if s["slowest_s"] is not None else "n/a"
        print(f"{(s['provider'] + ':' + s['model'])[:58]:58} {s['usable']:>3}/{s['calls']:<3}  {med:>7} {slow:>8}  {fails}")


def parse_models(spec: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for item in spec:
        name, _, model = item.partition("=")
        out.setdefault(name, []).append(model)
    return out


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    run = sub.add_parser("run")
    run.add_argument("--models", nargs="+", required=True, help="provider=model pairs")
    run.add_argument("--rounds", type=int, default=3)
    run.add_argument("--gap", type=float, default=480, help="seconds from the start of one round to the next")
    run.add_argument("--prompts", type=int, default=3)
    run.add_argument("--out", default="probe.json")
    rep = sub.add_parser("report")
    rep.add_argument("file")
    args = ap.parse_args()

    if args.cmd == "list":
        for name in PROVIDERS:
            try:
                ids = await list_models(name)
                print(f"{name}: {len(ids)} models" if ids else f"{name}: no key")
                for i in ids:
                    print("   ", i)
            except Exception as exc:  # noqa: BLE001
                status = getattr(getattr(exc, "response", None), "status_code", None)
                print(f"{name}: could not list ({type(exc).__name__}, HTTP {status})")
        return 0

    if args.cmd == "report":
        print_report(json.loads(Path(args.file).read_text(encoding="utf-8"))["calls"])
        return 0

    wanted = parse_models(args.models)
    items = prompts(args.prompts)
    out = Path(args.out)
    rows: list[dict] = []

    def log(r: dict) -> None:
        rows.append(r)
        note = r.get("verdict") or f"{r['kind']} {r.get('status') or ''} {r.get('message', '')[:70]}"
        print(f"{r['at']} r{r['round']} {r['provider']}:{r['model'][:44]:44} {r['seconds']:>6}s  {note}", flush=True)
        out.write_text(json.dumps({"prompts": [n for n, _ in items], "calls": rows}, indent=1), encoding="utf-8")

    print("prompts:", ", ".join(f"{n} ({len(p)} chars)" for n, p in items), flush=True)
    await asyncio.gather(*(probe_provider(name, models, items, args.rounds, args.gap, log)
                           for name, models in wanted.items()))
    print()
    print_report(rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
