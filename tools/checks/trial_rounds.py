"""Trial rounds: test the classifier on repos it has never seen, then retrain it on everything Bolt has judged.

    python tools/checks/trial_rounds.py run --hours 12      # a round after each Bolt pass, at most one an hour
    python tools/checks/trial_rounds.py round               # one round now

A round waits until at least MIN_EXAM repos are ready for the exam (judged by Bolt, never trained on),
so no exam is too small to mean anything; until then nothing is tested and nothing is retrained. Then:
  1. writes the intake's repo names (data/trial/intake/added.jsonl), census and sampler together, minus the
     fixed exam's repos (those are never trained on, so they would otherwise sit every hourly exam);
  2. runs `trial_classifier.py test` on that list. The test leaves out every repo the current model was
     trained on and every repo Bolt has not judged yet, so it only grades repos new to the model, with the
     cuts that were fixed when the model was trained;
  3. keeps a copy of the model it just tested, then retrains with `train --with-db-verdicts`, so the next
     round's model has learned from this round's repos and is graded on the next hour's;
  4. if the fixed exam exists (tools/checks/trial_fixed_exam.py), retrains without its repos and grades the
     new model on it, so every round's model also sits one and the same exam.
Each round's figures go to data/trial/classifier/rounds.jsonl for the status page. Testing only: nothing
here touches the database (the classifier opens it read only) or anything used in production.
Stop: create data/trial/classifier/STOP_ROUNDS.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CLS = ROOT / "data" / "trial" / "classifier"
INTAKE = ROOT / "data" / "trial" / "intake"
JUDGE_LOG = ROOT / "data" / "trial" / "judge_new.log"
ROUNDS = CLS / "rounds.jsonl"
LOG = CLS / "rounds.log"
SCRIPT = ROOT / "tools" / "checks" / "trial_classifier.py"
FIXED = ROOT / "tools" / "checks" / "trial_fixed_exam.py"
UNSURE = ROOT / "tools" / "checks" / "trial_unsure_first.py"
EXAM = CLS / "fixed_exam.txt"
SOURCES = {"census-trial": "census", "sampler": "sampler"}
MIN_EXAM = 250  # repos an hourly exam needs before it is held
CALIBRATION = CLS / "calibration.txt"  # fixed fair set the safe line is set on (trial_fixed_exam.py calibration)
CUT_RE = re.compile(r"(98% cut|99% cut|5% leak cut) t=([\d.]+): settled (\d+) \(([\d.]+)%\), agreement ([\d.]+)% "
                    r"\(always show on the same repos ([\d.]+)%\); settled as hide (\d+) \((\d+) Bolt agrees\); "
                    r"Bolt hides settled as show (\d+) of (\d+)")
COMPARED_RE = re.compile(r"Compared: (\d+) repos \((\d+) of them held")
SHOWS_RE = re.compile(r"Bolt shows (\d+) \(([\d.]+)%\), hides (\d+)")


def say(msg: str) -> None:
    line = f"{datetime.now():%H:%M:%S} {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def run(args: list[str], timeout: int = 3600) -> tuple[int, str]:
    p = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=ROOT, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def parse(text: str) -> dict:
    out: dict = {"cuts": {}}
    m = COMPARED_RE.search(text)
    if m:
        out["compared"], out["held"] = int(m.group(1)), int(m.group(2))
    m = SHOWS_RE.search(text)
    if m:
        out["bolt_show_share"], out["bolt_hides"] = float(m.group(2)), int(m.group(3))
    for m in CUT_RE.finditer(text):
        name = m.group(1)
        if name in out["cuts"]:
            continue  # the first match is the fixed cut; later text may repeat names
        out["cuts"][name] = {"t": float(m.group(2)), "settled": int(m.group(3)), "share": float(m.group(4)),
                             "agree": float(m.group(5)), "always_show": float(m.group(6)),
                             "settled_hide": int(m.group(7)), "settled_hide_ok": int(m.group(8)),
                             "hides_shown": int(m.group(9)), "hides": int(m.group(10))}
    return out


def judge_passes() -> int:
    if not JUDGE_LOG.exists():
        return 0
    return sum(1 for l in JUDGE_LOG.read_text(encoding="utf-8", errors="replace").splitlines()
               if "failed rows keep their old status" in l)


def fixed_exam_names() -> set[str]:
    if not EXAM.exists():
        return set()
    return {l.strip().lower() for l in EXAM.read_text(encoding="utf-8").splitlines()
            if l.strip() and not l.startswith("#")}


def exam_names() -> list[str]:
    """Every repo the intake added, census and sampler together, minus the fixed exam."""
    skip = fixed_exam_names()
    added = [json.loads(l) for l in (INTAKE / "added.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    return list(dict.fromkeys(r["repo"] for r in added if r["source"] in SOURCES and r["repo"].lower() not in skip))


def ready() -> int:
    """How many repos the next exam would have: judged by Bolt, not trained on, not benchmark."""
    sys.path.insert(0, str(SCRIPT.parent))
    import trial_classifier as tc
    from trial_fixed_exam import load_model
    con = tc.connect_ro(tc.DB_PATH)
    try:
        verdicts = tc.bolt_verdicts(con, "bolt")
    finally:
        con.close()
    b = load_model(CLS / "model.joblib")
    trained = set(b["train_repos"]) | set(b.get("calibration", []))
    bench = tc.benchmark_names()
    return sum(1 for n in exam_names() if (k := n.lower()) in verdicts and k not in trained and k not in bench)


def one_round(k: int) -> None:
    model_t = (CLS / "model.joblib").stat().st_mtime
    rec = {"round": k, "utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "model_trained": datetime.fromtimestamp(model_t, timezone.utc).isoformat(timespec="seconds"),
           "tests": {}}
    lst = CLS / "names_mixed.txt"
    lst.write_text("\n".join(exam_names()) + "\n", encoding="utf-8")
    out = CLS / f"test_round{k}_mixed.txt"
    code, text = run(["test", "--repos", str(lst), "--out", str(out)])
    if code != 0:
        say(f"round {k}: test failed ({code}): {text[-400:]}")
    elif "nothing to compare yet" in text:
        say(f"round {k}: nothing new to compare yet")
    else:
        rec["tests"]["mixed"] = parse(out.read_text(encoding="utf-8"))
        say(f"round {k}: tested on {rec['tests']['mixed'].get('compared')} new repos")
    for name in ("model.joblib", "report.txt"):
        src = CLS / name
        if src.exists():
            shutil.copy2(src, CLS / f"{src.stem}_round{k}{src.suffix}")
    say(f"round {k}: retraining on everything Bolt has judged")
    t0 = time.time()
    # Step 3 (11 Dec 2026): the word-reading variant, its safe line set on a fixed fair calibration set with a
    # 90% sure margin. On the fixed exam: 46% decided alone, 14 of 259 hides slipping (the old design: 33).
    train = (["train", "--with-db-verdicts", "--variants", "words", "--variant", "words", "--line-sure", "0.9"]
             + (["--calibrate-file", str(CALIBRATION)] if CALIBRATION.exists() else ["--calibrate", "3000"])
             + (["--holdout", str(EXAM)] if EXAM.exists() else []))
    code, text = run(train, timeout=5400)
    rec["retrain_seconds"] = round(time.time() - t0)
    rec["retrain_ok"] = code == 0
    m = re.search(r"Labelled repos: (\d+)", (CLS / "report.txt").read_text(encoding="utf-8")) if code == 0 else None
    rec["retrained_on"] = int(m.group(1)) if m else None
    if code != 0:
        say(f"round {k}: retrain failed ({code}): {text[-600:]}")
    elif EXAM.exists():
        # The model just trained is the one round k+1 tests, so its fixed-exam score is filed under k+1.
        p = subprocess.run([sys.executable, str(FIXED), "score", "--model", str(CLS / "model.joblib"),
                            "--label", f"round {k + 1}"], cwd=ROOT, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=3600)
        say(f"round {k}: fixed exam for the new model: {((p.stdout or '') + (p.stderr or '')).strip()[-300:]}")
        # The new model re-ranks the waiting repos, so local Bolt judges the ones it is least sure about first.
        p = subprocess.run([sys.executable, str(UNSURE)], cwd=ROOT, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=7200)
        found = [l for l in ((p.stdout or '') + (p.stderr or '')).splitlines() if "unsure-first list" in l]
        say(f"round {k}: {found[-1] if found else 'unsure-first list not written: ' + (p.stderr or '').strip()[-300:]}")
    with open(ROUNDS, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")
    say(f"round {k}: done (retrain {'ok' if code == 0 else 'FAILED'}, {rec['retrain_seconds']}s)")


def next_round_number() -> int:
    if not ROUNDS.exists():
        return 1
    done = [json.loads(l).get("round", 0) for l in ROUNDS.read_text(encoding="utf-8").splitlines() if l.strip()]
    return 1 + max(done, default=0)


def run_cmd(args) -> int:
    end = time.time() + args.hours * 3600
    last_pass, last_start = judge_passes(), 0.0
    if args.now:
        last_pass -= 1
    say(f"rounds for {args.hours} hours; Bolt passes so far {judge_passes()}")
    while time.time() < end:
        if (CLS / "STOP_ROUNDS").exists():
            say("STOP_ROUNDS found; stopping")
            return 0
        passes = judge_passes()
        if passes > last_pass and time.time() - last_start >= args.gap * 60:
            last_pass = passes
            try:
                n = ready()
                if n < MIN_EXAM:
                    say(f"waiting: {n} of {MIN_EXAM} repos ready for the next exam")
                else:
                    last_start = time.time()
                    one_round(next_round_number())
            except Exception as exc:  # noqa: BLE001
                say(f"round failed: {type(exc).__name__}: {exc}")
        time.sleep(60)
    say("hours reached")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--hours", type=float, default=12)
    r.add_argument("--gap", type=float, default=50, help="minutes between round starts, at least")
    r.add_argument("--now", action="store_true", help="count the latest finished Bolt pass as new")
    sub.add_parser("round")
    args = ap.parse_args()
    CLS.mkdir(parents=True, exist_ok=True)
    if args.cmd == "round":
        one_round(next_round_number())
        return 0
    return run_cmd(args)


if __name__ == "__main__":
    sys.exit(main())
