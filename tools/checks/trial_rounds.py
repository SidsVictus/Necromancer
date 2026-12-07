"""Trial rounds: test the classifier on repos it has never seen, then retrain it on everything Bolt has judged.

    python tools/checks/trial_rounds.py run --hours 12      # a round after each Bolt pass, at most one an hour
    python tools/checks/trial_rounds.py round               # one round now

A round:
  1. writes the intake's repo names (data/trial/intake/added.jsonl), split by source;
  2. runs `trial_classifier.py test` on each list. The test leaves out every repo the current model was
     trained on and every repo Bolt has not judged yet, so it only grades repos new to the model, with the
     cuts that were fixed when the model was trained;
  3. keeps a copy of the model it just tested, then retrains with `train --with-db-verdicts`, so the next
     round's model has learned from this round's repos and is graded on the next hour's.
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
SOURCES = {"census-trial": "census", "sampler": "sampler"}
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


def one_round(k: int) -> None:
    added = [json.loads(l) for l in (INTAKE / "added.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    model_t = (CLS / "model.joblib").stat().st_mtime
    rec = {"round": k, "utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "model_trained": datetime.fromtimestamp(model_t, timezone.utc).isoformat(timespec="seconds"),
           "tests": {}}
    for src, short in SOURCES.items():
        names = [r["repo"] for r in added if r["source"] == src]
        if not names:
            continue
        lst = CLS / f"names_{short}.txt"
        lst.write_text("\n".join(names) + "\n", encoding="utf-8")
        out = CLS / f"test_round{k}_{short}.txt"
        code, text = run(["test", "--repos", str(lst), "--out", str(out)])
        if code != 0:
            say(f"round {k}: test on {short} failed ({code}): {text[-400:]}")
            continue
        if "nothing to compare yet" in text:
            say(f"round {k}: {short}: nothing new to compare yet")
            continue
        rec["tests"][short] = parse(out.read_text(encoding="utf-8"))
        say(f"round {k}: tested on {short}: {rec['tests'][short].get('compared')} repos")
    for name in ("model.joblib", "report.txt"):
        src = CLS / name
        if src.exists():
            shutil.copy2(src, CLS / f"{src.stem}_round{k}{src.suffix}")
    say(f"round {k}: retraining on everything Bolt has judged")
    t0 = time.time()
    code, text = run(["train", "--with-db-verdicts"], timeout=5400)
    rec["retrain_seconds"] = round(time.time() - t0)
    rec["retrain_ok"] = code == 0
    m = re.search(r"Labelled repos: (\d+)", (CLS / "report.txt").read_text(encoding="utf-8")) if code == 0 else None
    rec["retrained_on"] = int(m.group(1)) if m else None
    if code != 0:
        say(f"round {k}: retrain failed ({code}): {text[-600:]}")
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
            last_pass, last_start = passes, time.time()
            try:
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
