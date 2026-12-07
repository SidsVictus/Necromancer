"""How many tokens one Archivist call really costs, as the provider counts them.

    python tools/checks/measure_tokens.py
    python tools/checks/measure_tokens.py --models nim=poolside/laguna-xs-2.1 --n 30

Sends N real v3 prompts (spread across the pool, short and long READMEs alike)
to each model, one at a time, and keeps the provider's own usage numbers:
prompt tokens, completion tokens and, where the server reports them,
reasoning tokens. Then it scales the prompt side to the whole pool by
characters per token. Writes data/throughput/tokens.json. Keys, headers and
URLs are never printed or written.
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
sys.path.insert(0, str(Path(__file__).resolve().parent))

DEFAULT_MODELS = "nim=nvidia/nemotron-3.5-bolt-e4b,nim=poolside/laguna-xs-2.1"
OUT = ROOT / "data" / "throughput" / "tokens.json"


def pick_spread(order: list[str], n: int) -> list[str]:
    step = max(len(order) // n, 1)
    return order[::step][:n]


async def one_call(provider, prompt: str) -> dict:
    started = time.monotonic()
    for attempt in range(4):
        try:
            resp = await asyncio.wait_for(provider.client.post(provider._path(), json=provider._payload(prompt)), 90)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "problem": type(exc).__name__}
        if resp.status_code == 429 and attempt < 3:
            await asyncio.sleep(10 * (attempt + 1))
            continue
        if resp.status_code != 200:
            return {"ok": False, "problem": f"HTTP {resp.status_code}"}
        data = resp.json()
        usage = data.get("usage") or {}
        details = usage.get("completion_tokens_details") or {}
        choice = (data.get("choices") or [{}])[0] or {}
        msg = choice.get("message") or {}
        return {
            "ok": True,
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "reasoning_tokens": details.get("reasoning_tokens"),
            "total_tokens": usage.get("total_tokens"),
            "answer_chars": len(msg.get("content") or ""),
            "reasoning_chars": len(msg.get("reasoning_content") or msg.get("reasoning") or ""),
            "finish": choice.get("finish_reason"),
            "seconds": round(time.monotonic() - started, 2),
        }
    return {"ok": False, "problem": "HTTP 429 four times"}


def summary(rows: list[dict], all_chars: list[int]) -> dict:
    ok = [r for r in rows if r.get("ok") and r.get("prompt_tokens")]
    if not ok:
        return {"calls": len(rows), "usable": 0}
    cpt = sum(r["prompt_chars"] for r in ok) / sum(r["prompt_tokens"] for r in ok)
    comp = [r["completion_tokens"] or 0 for r in ok]
    reas = [r["reasoning_tokens"] for r in ok if r.get("reasoning_tokens") is not None]
    return {
        "calls": len(rows),
        "usable": len(ok),
        "prompt_tokens_mean_sample": round(statistics.mean(r["prompt_tokens"] for r in ok)),
        "prompt_tokens_median_sample": round(statistics.median(r["prompt_tokens"] for r in ok)),
        "chars_per_token": round(cpt, 2),
        "prompt_tokens_mean_whole_pool": round(statistics.mean(all_chars) / cpt),
        "completion_tokens_mean": round(statistics.mean(comp)),
        "completion_tokens_median": round(statistics.median(comp)),
        "completion_tokens_max": max(comp),
        "reasoning_tokens_mean": round(statistics.mean(reas)) if reas else None,
        "finish_reasons": sorted({str(r.get("finish")) for r in ok}),
    }


async def main_async(args) -> int:
    import measure_throughput as mt
    from necromancer.agents import providers as P

    order, prompts = mt.load_prompts()
    chosen = pick_spread(order, args.n)
    all_chars = [len(p) for p in prompts.values()]
    result = {"measured_at": time.strftime("%Y-%m-%d %H:%M:%S %z"), "n_per_model": args.n,
              "pool_prompts": len(all_chars), "pool_prompt_chars_mean": round(statistics.mean(all_chars)),
              "models": {}}
    for spec in [s.strip() for s in args.models.split(",") if s.strip()]:
        name, _, model = spec.partition("=")
        prov = P.build_provider(P.load_provider_config(name.strip().lower(), model=model.strip()))
        rows = []
        try:
            for i, repo in enumerate(chosen):
                row = await one_call(prov, prompts[repo])
                row["prompt_chars"] = len(prompts[repo])
                rows.append(row)
                print(f"{model} {i + 1}/{len(chosen)}: {row.get('prompt_tokens')} in, "
                      f"{row.get('completion_tokens')} out" + ("" if row["ok"] else f" ({row['problem']})"), flush=True)
                await asyncio.sleep(args.gap)
        finally:
            await prov.close()
        result["models"][spec] = {"max_tokens_setting": prov.config.max_tokens, **summary(rows, all_chars),
                                  "rows": rows}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, indent=1), encoding="utf-8")
    for spec, s in result["models"].items():
        print(spec, {k: v for k, v in s.items() if k != "rows"})
    print(f"written: {OUT}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--models", default=DEFAULT_MODELS)
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--gap", type=float, default=2.0, help="seconds between calls")
    return asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
