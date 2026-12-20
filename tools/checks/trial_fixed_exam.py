"""Trial: one fixed exam that no classifier model ever trains on, so any two models can be compared fairly.

The hourly rounds grade each model on the newest repos, which are a different (and often tiny) exam every
hour, so a model can look better or worse just because its exam was easier or harder. This file keeps a
fixed set of census repos that Bolt has judged aside for good: `train --holdout` never learns from them.

    python tools/checks/trial_fixed_exam.py make                 # pick the exam once (refuses to redo it)
    python tools/checks/trial_fixed_exam.py score --model PATH --label "round 51"
    python tools/checks/trial_fixed_exam.py curve                # train from scratch on more and more repos

`curve` answers "does more data help?": it trains fresh models on the earliest N verdicts (N growing), each
without the exam, and scores every one on the same exam. Models go to data/trial/classifier/curve/.

Each score is one line in data/trial/classifier/fixed_exam.jsonl:
  decides_alone / slips   at the model's own safe cut (the one fixed when it was trained)
  best_share              the most it could decide with at most 5% of Bolt's hides slipping, the cut chosen
                          on the exam itself: optimistic, but blind to where training put the cut, so it
                          shows how well the model sorts repos, which is the part more data should improve.
Testing only: the database is opened read only and nothing used in production is touched.
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CLS = ROOT / "data" / "trial" / "classifier"
EXAM = CLS / "fixed_exam.txt"
SCORES = CLS / "fixed_exam.jsonl"
CURVE = CLS / "curve"
ADDED = ROOT / "data" / "trial" / "intake" / "added.jsonl"
DB = ROOT / "data" / "necromancer.db"
SCRIPT = ROOT / "tools" / "checks" / "trial_classifier.py"
BENCH_FILES = [ROOT / "data" / "benchmark_draw.json", ROOT / "data" / "benchmark_draw_200.json"]
CURVE_SIZES = [1000, 4000, 8000, 12000, 16000, None]  # None = every verdict there is

COMPARED_RE = re.compile(r"Compared: (\d+) repos")
SHOWS_RE = re.compile(r"Bolt shows (\d+) \(([\d.]+)%\), hides (\d+)")
CUT_RE = re.compile(r"5% leak cut t=([\d.]+): settled (\d+) \(([\d.]+)%\).*?Bolt hides settled as show (\d+) of (\d+)")
BEST_RE = re.compile(r"at most 5% of hides leaking at ([\d.]+)% \(t=([\d.]+)\)")
TRAINED_RE = re.compile(r"Labelled repos: (\d+)")


def say(msg: str) -> None:
    print(f"{datetime.now():%H:%M:%S} {msg}", flush=True)


def classifier(args: list[str], timeout: int = 7200) -> tuple[int, str]:
    p = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=ROOT, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def benchmark() -> set[str]:
    """The 200 benchmark repos, read the way trial_classifier.benchmark_names reads them."""
    out: set[str] = set()
    for p in BENCH_FILES:
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            for r in data.get("rows", []) + data.get("slots", []):
                if r.get("full_name"):
                    out.add(r["full_name"].lower())
    return out


def cmd_make(args) -> int:
    if EXAM.exists() and not args.force:
        say(f"{EXAM} exists already; the exam stays fixed (--force to pick a new one, which resets the scores)")
        return 1
    census = {json.loads(l)["repo"].lower() for l in ADDED.read_text(encoding="utf-8").splitlines()
              if l.strip() and json.loads(l).get("source") == "census-trial"}
    con = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True, timeout=60)
    judged = sorted(n for (n,) in con.execute(
        "SELECT full_name FROM repos WHERE classified_by LIKE '%bolt%' AND status != 'UNKNOWN'")
        if n.lower() in census)
    bench = benchmark()
    pool = [n for n in judged if n.lower() not in bench]
    random.Random(args.seed).shuffle(pool)
    pick = sorted(pool[:args.size])
    EXAM.write_text(f"# fixed exam, {len(pick)} census repos Bolt judged, picked "
                    f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC (seed {args.seed}); never trained on\n"
                    + "\n".join(pick) + "\n", encoding="utf-8")
    if SCORES.exists():
        SCORES.rename(SCORES.with_name(f"fixed_exam_before_{datetime.now():%Y%m%d_%H%M}.jsonl"))
    say(f"picked {len(pick)} of {len(pool)} judged census repos -> {EXAM}")
    return 0


CALIBRATION = CLS / "calibration.txt"
# From 10 Dec 2026 18:11 UTC local Bolt judged the repos the classifier was least sure about first, so verdicts
# after that are not a fair sample of the census. The calibration set comes only from verdicts before it.
UNSURE_FIRST_FROM = "2026-12-10 18:11:00"


def cmd_calibration(args) -> int:
    """A fixed random set of census repos to set the safe line on: kept out of training, not the exam."""
    if CALIBRATION.exists() and not args.force:
        say(f"{CALIBRATION} exists already (--force to pick a new one)")
        return 1
    census = {json.loads(l)["repo"].lower() for l in ADDED.read_text(encoding="utf-8").splitlines()
              if l.strip() and json.loads(l).get("source") == "census-trial"}
    exam = {l.strip().lower() for l in EXAM.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")}
    con = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True, timeout=60)
    judged = sorted(n for (n,) in con.execute(
        "SELECT full_name FROM repos WHERE classified_by LIKE '%bolt%' AND status != 'UNKNOWN' AND last_attempt_at < ?",
        (UNSURE_FIRST_FROM,)) if n.lower() in census)
    bench = benchmark()
    pool = [n for n in judged if n.lower() not in bench and n.lower() not in exam]
    random.Random(args.seed).shuffle(pool)
    pick = sorted(pool[:args.size])
    CALIBRATION.write_text(f"# calibration set, {len(pick)} census repos Bolt judged before {UNSURE_FIRST_FROM} UTC, "
                           f"picked {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC (seed {args.seed}); never trained "
                           "on, not in the fixed exam; the safe line is set on them\n" + "\n".join(pick) + "\n",
                           encoding="utf-8")
    say(f"picked {len(pick)} of {len(pool)} -> {CALIBRATION}")
    return 0


def load_model(path: Path) -> dict:
    """A saved model. trial_classifier runs as a script, so its pickles name the class __main__.TrialModel."""
    import __main__
    import joblib
    sys.path.insert(0, str(SCRIPT.parent))
    import trial_classifier
    __main__.TrialModel = trial_classifier.TrialModel
    return joblib.load(path)


def score(model: Path, label: str) -> dict | None:
    """Grade one model on the fixed exam and append the result to fixed_exam.jsonl."""
    out = CLS / "fixed_exam_reports" / f"{re.sub(r'[^A-Za-z0-9]+', '_', label).strip('_')}.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    code, text = classifier(["test", "--repos", str(EXAM), "--model", str(model), "--out", str(out)])
    if code != 0 or "nothing to compare yet" in text or not out.exists():
        say(f"{label}: no score ({code}): {text[-300:]}")
        return None
    rep = out.read_text(encoding="utf-8")
    m_cmp, m_shows, m_cut, m_best = (r.search(rep) for r in (COMPARED_RE, SHOWS_RE, CUT_RE, BEST_RE))
    if not (m_cmp and m_shows and m_cut and m_best):
        say(f"{label}: could not read {out}")
        return None
    bundle = load_model(model)
    rec = {"label": label, "utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "model": str(model.relative_to(ROOT)), "model_created": bundle.get("created"),
           "trained_on": len(bundle.get("train_repos", [])), "compared": int(m_cmp.group(1)),
           "hides": int(m_shows.group(3)), "cut_t": float(m_cut.group(1)),
           "decides_alone": float(m_cut.group(3)), "slips": int(m_cut.group(4)),
           "best_share": float(m_best.group(1)), "best_t": float(m_best.group(2))}
    with open(SCORES, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")
    say(f"{label}: trained on {rec['trained_on']:,}; exam {rec['compared']:,} ({rec['hides']} hides); "
        f"decides alone {rec['decides_alone']}% with {rec['slips']} slips; best {rec['best_share']}%")
    return rec


def cmd_score(args) -> int:
    if not EXAM.exists():
        say("no fixed exam yet; run make first")
        return 1
    return 0 if score(Path(args.model).resolve(), args.label) else 1


def cmd_curve(args) -> int:
    if not EXAM.exists():
        say("no fixed exam yet; run make first")
        return 1
    sizes = [None if s == "all" else int(s) for s in args.sizes.split(",")] if args.sizes else CURVE_SIZES
    for n in sizes:
        tag = "all" if n is None else str(n)
        d = CURVE / f"n{tag}"
        train = ["train", "--with-db-verdicts", "--holdout", str(EXAM), "--out-dir", str(d)]
        if n is not None:
            train += ["--max-db-verdicts", str(n)]
        if (d / "model.joblib").exists():
            say(f"curve {tag}: model already trained, scoring it")
            score(d / "model.joblib", f"curve {tag}")
            continue
        say(f"curve: training on the earliest {tag} saved verdicts (plus the speed-test repos) ...")
        code, text = classifier(train)
        if code != 0:
            say(f"curve {tag}: training failed ({code}): {text[-600:]}")
            continue
        score(d / "model.joblib", f"curve {tag}")
    say("curve done")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    mk = sub.add_parser("make")
    mk.add_argument("--size", type=int, default=3000)
    mk.add_argument("--seed", type=int, default=7)
    mk.add_argument("--force", action="store_true")
    ca = sub.add_parser("calibration")
    ca.add_argument("--size", type=int, default=3000)
    ca.add_argument("--seed", type=int, default=11)
    ca.add_argument("--force", action="store_true")
    sc = sub.add_parser("score")
    sc.add_argument("--model", required=True)
    sc.add_argument("--label", required=True)
    cv = sub.add_parser("curve")
    cv.add_argument("--sizes", default="", help="comma list of N, 'all' for every verdict (default 1000..all)")
    args = ap.parse_args()
    return {"make": cmd_make, "calibration": cmd_calibration, "score": cmd_score, "curve": cmd_curve}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
