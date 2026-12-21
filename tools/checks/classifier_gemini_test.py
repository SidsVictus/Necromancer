"""Fair test: can the classifier settle the clear cases among NEW repos, so Gemini Decision 2 reads only the rest?

The classifier was trained on Gemini's verdicts, but those repos were mostly ones Bolt had already shown. The
repos waiting now are fresh from the collector, so this draws a random sample of never-judged repos (the
unread queue), lets the project's own free checks (precheck) settle what they can, then gets the classifier's
P(show) and Gemini's verdict for each of the rest, and compares them. Read only: no verdict is written.

    python tools/checks/classifier_gemini_test.py --n 300 --model data/trial/classifier/gemini2/model.joblib

Gemini requests count toward the same daily quota file as gemini_judge.py (quota.json). Pace: under 18 a minute,
so run it while the recheck is paused (STOP_GEMINI), or both slow down on the shared token limit.
Writes data/trial/classifier/fresh_test_<time>.jsonl and prints the settle table.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import gemini_judge as gj  # noqa: E402
import trial_classifier as tc  # noqa: E402
from sqlalchemy import select  # noqa: E402

OUT = ROOT / "data" / "trial" / "classifier"
GAP_S = 3.4  # about 17 requests a minute


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--seed", type=int, default=21)
    ap.add_argument("--model", default=str(OUT / "gemini2" / "model.joblib"))
    args = ap.parse_args()

    key = gj.Env().get("GEMINI_API_KEY")
    if not key:
        print("no GEMINI_API_KEY")
        return 1
    factory = gj.rw_factory()
    with factory() as s:
        ids = list(s.scalars(select(gj.Repo.id).where(gj.queue_condition("unread"))))
    print(f"unread repos: {len(ids):,}; drawing {args.n} at random (seed {args.seed})", flush=True)
    random.seed(args.seed)
    sample = random.sample(ids, min(args.n, len(ids)))

    archivist = gj.Archivist(provider=None)
    items, prechecked = [], 0
    with factory() as s:
        for rid in sample:
            repo = s.get(gj.Repo, rid)
            if gj.precheck(repo) is not None:
                prechecked += 1
                continue
            items.append({"id": rid, "repo": repo.full_name, "text": gj.prompt_text(archivist, repo),
                          "flag": gj.rules_flag_for(repo)})
    print(f"settled by the free checks: {prechecked}; left for a judge: {len(items)}", flush=True)

    t0 = time.time()
    import __main__  # the model was pickled from trial_classifier run as a script
    for k, v in vars(tc).items():
        if isinstance(v, type) and getattr(v, "__module__", "") in ("__main__", tc.__name__):
            setattr(__main__, k, v)
    bundle = tc.load_bundle(args.model)
    con = tc.connect_ro(tc.DB_PATH)
    rows, _missing, _skipped = tc._gather(bundle, con, [x["repo"] for x in items])
    preds = {p["repo"].lower(): p for p in tc.predict_rows(bundle, rows)} if rows else {}
    clf_s = time.time() - t0
    print(f"classifier: {len(preds)} predicted in {clf_s:.1f} s", flush=True)

    quotas = {"gemini-decision-2": gj.Quota(gj.Files().quota, gj.DAILY_CAP),
              "gemini-decision-1": gj.Quota(gj.Files().out / "quota_d1.json", gj.DAILY_CAP)}
    secs = {m: 0.0 for m in quotas}
    out = OUT / f"fresh_test_{datetime.now():%Y%m%d_%H%M}.jsonl"
    t1, asked, last = time.time(), 0, 0.0
    for i, x in enumerate(items, 1):
        if any(q.left() <= 0 for q in quotas.values()):
            print("a daily quota is used up; stopping here", flush=True)
            break
        wait = last + GAP_S - time.time()
        if wait > 0:
            time.sleep(wait)
        last = time.time()
        rec = {"repo": x["repo"], "clf": preds.get(x["repo"].lower())}
        for m, quota in quotas.items():
            tag = "d2" if m.endswith("2") else "d1"
            gj.MODEL = m
            for attempt in range(6):
                quota.spend()
                ts = time.time()
                code, data = gj.ask(key, x["text"])
                secs[m] += time.time() - ts
                if code == 200 or gj.failure_kind(code, data) != "retry":
                    break
                print(f"  {m}: HTTP {code} {gj.error_text(data)[:120]}", flush=True)
                time.sleep(30 * (attempt + 1))
            if code == 200:
                status_p, kind_p = gj.parse_answers(data)
                try:
                    d = gj.decide(status_p, kind_p, x["flag"])
                    rec |= {tag: d.verdict, tag + "_p": round(d.p_eligible, 4), tag + "_status": d.status.value}
                except ValueError as e:
                    rec[tag + "_error"] = str(e)
            else:
                rec[tag + "_error"] = f"HTTP {code}: {gj.error_text(data)[:200]}"
        rec["gemini"] = rec.get("d2")
        asked += 1
        with out.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")
        if i % 25 == 0:
            print(f"{i}/{len(items)} asked", flush=True)
    print("seconds a request: " + ", ".join(f"{m} {secs[m] / max(asked, 1):.2f}" for m in secs), flush=True)
    gem_s = time.time() - t1
    report(out, prechecked, clf_s, len(preds), gem_s, asked)
    return 0


def report(path: Path, prechecked: int, clf_s: float, n_pred: int, gem_s: float, asked: int) -> None:
    recs = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    recs = [r for r in recs if r.get("gemini") and r.get("clf")]
    n = len(recs)
    from collections import Counter
    g = Counter(r["gemini"] for r in recs)
    print(f"\nGemini on {n} fresh repos: show {g['show']}, hide {g['hide']}, hold {g['hold']}")
    print(f"speed: classifier {n_pred / max(clf_s, 1e-6):,.0f} repos a second (laptop CPU, embeddings included); "
          f"Gemini {asked / max(gem_s, 1) * 60:.1f} a minute at this pace")
    both = [r for r in recs if r.get("d1")]
    if both:
        same = sum(r["d1"] == r["d2"] for r in both)
        same_show = sum((r["d1"] == "show") == (r["d2"] == "show") for r in both)
        d1 = Counter(r["d1"] for r in both)
        print(f"Decision 1 on the same {len(both)}: show {d1['show']}, hide {d1['hide']}, hold {d1['hold']}; "
              f"same verdict as Decision 2 {same / len(both):.1%}, same show-or-not {same_show / len(both):.1%}")
        grid = Counter((r["d2"], r["d1"]) for r in both)
        print("  D2 \\ D1  " + "  ".join(f"{v:>5}" for v in ("show", "hide", "hold")))
        for a in ("show", "hide", "hold"):
            print(f"  {a:8} " + "  ".join(f"{grid[(a, b)]:>5}" for b in ("show", "hide", "hold")))
    print(f"{'cut':>5} {'settled':>8} {'share':>6} {'agree':>6} | {'clf show, Gemini not':>21} {'clf hide, Gemini show':>22}")
    for t in (0.5, 0.7, 0.8, 0.85, 0.9, 0.93, 0.95, 0.97, 0.98, 0.99):
        sett = [r for r in recs if r["clf"]["confidence"] >= t]
        if not sett:
            continue
        agree = sum((r["clf"]["verdict"] == "show") == (r["gemini"] == "show") for r in sett)
        bad_show = sum(r["clf"]["verdict"] == "show" and r["gemini"] != "show" for r in sett)
        bad_hide = sum(r["clf"]["verdict"] == "hide" and r["gemini"] == "show" for r in sett)
        print(f"{t:5.2f} {len(sett):8} {len(sett) / n:6.1%} {agree / len(sett):6.1%} | {bad_show:21} {bad_hide:22}")


if __name__ == "__main__":
    raise SystemExit(main())
