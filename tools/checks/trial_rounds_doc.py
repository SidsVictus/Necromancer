"""Trial rounds doc: docs/Trial Rounds.docx, rebuilt after every round of the classifier trial.

    python tools/checks/trial_rounds_doc.py build              # once
    python tools/checks/trial_rounds_doc.py watch --hours 14   # keep it current

Each round (tools/checks/trial_rounds.py) grades the classifier on repos it has never seen, then
retrains it. A round's score can move for two reasons: the model learned from more repos, or the
exam changed (different repos; from round 2 on, no near-empty repos, decision 26). To tell them
apart, this replays every round's exam from round 2 on with two models on exactly the same repos:
the round's own model and the previous round's model (trial_classifier.py test --model ...
--also-skip model_round{k}.joblib --judged-before <round start>). The gap between the two is what
the extra repos taught it. Replays are kept in data/trial/classifier/compare.jsonl.

A replay counts only with at least MIN_EXAM repos (on a 50-repo exam, 5 repos are 10 points), and the
replays are averaged weighted by size, never summed. A second, steadier measure is the fixed exam
(tools/checks/trial_fixed_exam.py): 3,000 census repos no model trains on, graded for every new model,
plus a learning curve of models trained from scratch on more and more repos.

Testing only: the database is read only, through trial_classifier.py.
Stop the watcher: create data/trial/classifier/STOP_ROUNDS_DOC.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from trial_rounds import SOURCES, fixed_exam_names, parse  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CLS = ROOT / "data" / "trial" / "classifier"
INTAKE = ROOT / "data" / "trial" / "intake"
JUDGE_LOG = ROOT / "data" / "trial" / "judge_new.log"
ROUNDS = CLS / "rounds.jsonl"
COMPARE = CLS / "compare.jsonl"
FIXED = CLS / "fixed_exam.jsonl"
LOG = CLS / "rounds_doc.log"
SCRIPT = ROOT / "tools" / "checks" / "trial_classifier.py"
DOC = ROOT / "docs" / "Trial Rounds.docx"
SAFE, LOOSE = "5% leak cut", "99% cut"
MIN_EXAM = 200  # a same-exam replay with fewer repos swings too much to count (rounds now wait for 250)
TARGET = 97  # plan v4: share of repos the classifier must settle for the census to finish in months

PASS_RE = re.compile(r"^=== pass at (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)")
FIN_RE = re.compile(r"Rows finished: (\d+) of (\d+)")
STAT_RE = re.compile(r"\b(MAINTAINED|COMPLETE|ABANDONED|DEAD|GENERATED|NOTHING_TO_READ) (\d+)")
SUM_RE = re.compile(r"eligible (\d+), ineligible (\d+)(?:, too little to judge (\d+))?, failed (\d+)")


def say(msg: str) -> None:
    line = f"{datetime.now():%H:%M:%S} {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return out


def utc(s: str) -> datetime:
    d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def hm(d: datetime) -> str:
    return d.astimezone().strftime("%H:%M")


def day_hm(d: datetime) -> str:
    return d.astimezone().strftime("%d %b, %H:%M").lstrip("0")


# -- replaying a round's exam with two models -------------------------------------------

def run_test(args: list[str]) -> tuple[int, str]:
    p = subprocess.run([sys.executable, str(SCRIPT), "test", *args], cwd=ROOT, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=3600)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def compare_round(rec: dict, want: set[str]) -> list[dict]:
    k = rec["round"]
    old_m, new_m = CLS / f"model_round{k - 1}.joblib", CLS / f"model_round{k}.joblib"
    if not (old_m.exists() and new_m.exists()):
        return []
    added = read_jsonl(INTAKE / "added.jsonl")
    skip = fixed_exam_names()
    out = []
    for src, short in list(SOURCES.items()) + [(None, "mixed")]:
        if short not in want:
            continue
        lst = CLS / f"names_compare_{short}.txt"
        lst.write_text("\n".join(r["repo"] for r in added if (src is None and r.get("source") in SOURCES
                                                              or r.get("source") == src)
                                 and r["repo"].lower() not in skip) + "\n", encoding="utf-8")
        res: dict = {"round": k, "source": short, "utc": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        for tag, model in (("new", new_m), ("old", old_m)):
            path = CLS / f"compare_round{k}_{short}_{tag}.txt"
            code, text = run_test(["--repos", str(lst), "--model", str(model), "--also-skip", str(new_m),
                                   "--judged-before", rec["utc"], "--out", str(path)])
            if code != 0 or "nothing to compare yet" in text:
                say(f"round {k} {short} {tag}: replay gave nothing ({code}): {text[-300:]}")
                res[tag] = None
            else:
                res[tag] = parse(path.read_text(encoding="utf-8"))
        say(f"round {k} {short}: replayed with both models")
        out.append(res)
    return out


def ensure_comparisons() -> None:
    done = {(c["round"], c["source"]) for c in read_jsonl(COMPARE)}
    for rec in read_jsonl(ROUNDS):
        k = rec.get("round", 0)
        want = {s for s in rec.get("tests", {}) if (k, s) not in done}
        if k < 2 or not want:
            continue
        for res in compare_round(rec, want):
            with open(COMPARE, "a", encoding="utf-8") as f:
                f.write(json.dumps(res) + "\n")


# -- what else happened between rounds -----------------------------------------------------

def bolt_passes() -> list[dict]:
    if not JUDGE_LOG.exists():
        return []
    passes: list[dict] = []
    cur, expect = None, False
    # utf-8-sig: PowerShell starts the log with a byte order mark, which would hide the first pass.
    for line in JUDGE_LOG.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        m = PASS_RE.match(line)
        if m:
            cur = {"start": datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").astimezone(timezone.utc),
                   "rows": 0, "eligible": 0, "ineligible": 0, "thin": 0, "failed": 0, "statuses": {},
                   "judge": "local" if "local Bolt" in line else "NVIDIA"}
            passes.append(cur)
            expect = False
            continue
        if cur is None:
            continue
        m = FIN_RE.search(line)
        if m:
            cur["rows"], expect = int(m.group(1)), True
            continue
        m = SUM_RE.search(line)
        if m:
            cur.update(eligible=int(m.group(1)), ineligible=int(m.group(2)), thin=int(m.group(3) or 0),
                       failed=int(m.group(4)))
            continue
        if expect and line.startswith("  ") and STAT_RE.search(line):
            cur["statuses"] = {a: int(b) for a, b in STAT_RE.findall(line)}
            expect = False
    return passes


def gaps(passes: list[dict], minutes: int = 40) -> list[tuple[datetime, datetime]]:
    out = []
    for a, b in zip(passes, passes[1:]):
        if (b["start"] - a["start"]).total_seconds() > minutes * 60:
            out.append((a["start"], b["start"]))
    return out


# -- the document --------------------------------------------------------------------------

def main_source(rec: dict) -> str | None:
    tests = rec.get("tests", {})
    for s in ("census", "mixed", "sampler"):
        if s in tests and tests[s].get("cuts", {}).get(SAFE):
            return s
    return None


def cut(t: dict | None, name: str) -> dict | None:
    return (t or {}).get("cuts", {}).get(name)


def learning(cmp: dict | None) -> float | None:
    if not cmp or not cut(cmp.get("old"), SAFE) or not cut(cmp.get("new"), SAFE):
        return None
    return cut(cmp["new"], SAFE)["share"] - cut(cmp["old"], SAFE)["share"]


def exam_size(cmp: dict | None) -> int:
    return int(((cmp or {}).get("new") or {}).get("compared", 0))


def learning_summary(cmps: dict) -> dict | None:
    """Every replay with at least MIN_EXAM repos, both sources: size-weighted average, ups and downs."""
    big = [(learning(c), exam_size(c)) for c in cmps.values() if exam_size(c) >= MIN_EXAM]
    big = [(x, n) for x, n in big if x is not None]
    if not big:
        return None
    return {"n": len(big), "repos": sum(n for _, n in big),
            "avg": sum(x * n for x, n in big) / sum(n for _, n in big),
            "up": sum(1 for x, _ in big if x >= 1), "down": sum(1 for x, _ in big if x <= -1),
            "small": sum(1 for c in cmps.values() if learning(c) is not None and exam_size(c) < MIN_EXAM)}


def curve_note(scores: list[dict]) -> str | None:
    curve = sorted((s for s in scores if s["label"].startswith("curve ")), key=lambda s: s["trained_on"])
    if len(curve) < 2:
        return None
    a, b = curve[0], curve[-1]
    return (f"Trained from scratch and graded on the same {b['compared']:,} repos, a model that learned from "
            f"{a['trained_on']:,} repos sorts well enough to decide {a['best_share']:.1f}% alone (at most 5% of "
            f"Bolt's hides slipping); one that learned from {b['trained_on']:,} repos, {b['best_share']:.1f}%. "
            f"That gap is what more data alone buys.")


def build() -> bool:
    from docx import Document
    from docx.shared import Pt, RGBColor

    rounds = sorted(read_jsonl(ROUNDS), key=lambda r: r.get("round", 0))
    cmps = {(c["round"], c["source"]): c for c in read_jsonl(COMPARE)}
    passes = bolt_passes()
    hours = read_jsonl(INTAKE / "hours.jsonl")
    now = datetime.now(timezone.utc)

    doc = Document()
    st = doc.styles["Normal"]
    st.font.name, st.font.size = "Calibri", Pt(11)
    doc.add_heading("Trial Rounds", 0)
    sub = doc.add_paragraph(f"Rebuilt by itself after every round. Last update {day_hm(now)}.")
    sub.runs[0].font.color.rgb = RGBColor(0x66, 0x66, 0x66)

    # The short version
    doc.add_heading("The short version", 1)
    graded = [r for r in rounds if main_source(r)]
    first = next((r for r in graded if r.get("round") == 1), None)
    last = graded[-1] if graded else None
    if last:
        s = main_source(last)
        c = cut(last["tests"][s], SAFE)
        line = (f"Latest is round {last['round']} ({day_hm(utc(last['utc']))}). The classifier decides "
                f"{c['share']:.1f}% of new repos without Bolt and lets {c['hides_shown']} of the "
                f"{c['hides']} repos Bolt hides slip through.")
        if first and first is not last:
            f1 = cut(first["tests"][main_source(first)], SAFE)
            line += f" In round 1 it decided {f1['share']:.1f}%."
        doc.add_paragraph(line)
        ls = learning_summary(cmps)
        if ls:
            doc.add_paragraph(
                f"Measured fairly (the old and new model on the same repos), each retraining has made it decide "
                f"{ls['avg']:+.1f} points more on average, over the {ls['n']} same-exam replays with at least "
                f"{MIN_EXAM} repos ({ls['repos']:,} repos in all, averaged by size). {ls['up']} went up by a point "
                f"or more, {ls['down']} went down. {ls['small']} smaller replays are left out: they swing too much "
                f"to mean anything.")
        else:
            doc.add_paragraph(f"No same-exam replay has {MIN_EXAM} repos yet, so there is no fair learning figure.")
        scores = read_jsonl(FIXED)
        note = curve_note(scores)
        if note:
            doc.add_paragraph(note)
        rnd = [s for s in scores if s["label"].startswith("round ")]
        if rnd:
            f0, fl = rnd[0], rnd[-1]
            line = (f"On the fixed exam ({fl['compared']:,} census repos no model trains on), the newest model "
                    f"({fl['label']}) decides {fl['decides_alone']:.1f}% alone with {fl['slips']} of "
                    f"{fl['hides']} hides slipping.")
            if f0 is not fl:
                line += f" The first model graded on it ({f0['label']}) decided {f0['decides_alone']:.1f}%."
            doc.add_paragraph(line)
        doc.add_paragraph(f"For the census plan to finish in months it needs about {TARGET}%. "
                          f"Below that, Bolt still reads most repos.")
    else:
        doc.add_paragraph("No round has finished yet.")
    off = gaps(passes)
    if off:
        doc.add_paragraph("Times Bolt did not run (laptop off or asleep): " + "; ".join(
            f"{day_hm(a)} to {day_hm(b)}" for a, b in off) + ". Nothing is lost in a gap: the next round "
            "covers whatever arrived.")

    # How to read this
    doc.add_heading("How to read this", 1)
    for text in (
        "Bolt is the teacher and the classifier is the student. Every round is an exam: repos the student has "
        "never seen, which Bolt has already judged. After the exam the student studies everything Bolt has "
        "judged so far, and sits the next exam on the next batch of new repos.",
        "Decides alone: the share of repos the classifier is sure enough about to settle without Bolt. "
        "Higher is better, because Bolt then has less to read.",
        "Slip through: repos Bolt would hide that the classifier would show. Lower is better. The safe "
        "setting was chosen so that at most about 1 in 20 of Bolt's hides slip through; the looser setting "
        "decides more and lets more slip.",
        "Learning (same exam): last round's model and this round's model sit exactly the same exam. The "
        "difference is what the extra repos taught it, with luck and easier repos taken out. Shown in "
        f"brackets when the exam had fewer than {MIN_EXAM} repos: then a handful of repos moves it by many "
        "points, so it is left out of the average.",
        "Fixed exam: 3,000 random census repos that no model ever trains on. Every new model sits it, so "
        "unlike the hourly exams it never gets easier or harder. Best possible is how much a model could "
        "decide if its safe line were set on the exam itself: it shows how well the model sorts repos, "
        "apart from where training happened to put the line.",
    ):
        doc.add_paragraph(text, style="List Bullet")

    # Table
    doc.add_heading("All rounds", 1)
    head = ["Round", "Time", "Learned from", "Exam", "Decides alone (safe)", "Slip through (safe)",
            "Decides alone (looser)", "Learning (same exam)"]
    table = doc.add_table(rows=1, cols=len(head))
    table.style = "Light Grid Accent 1"
    for cell, h in zip(table.rows[0].cells, head):
        cell.text = h
    prev_trained = None
    by_round = {r.get("round", 0): r for r in rounds}
    for r in rounds:
        k, s = r.get("round", 0), main_source(r)
        before = by_round.get(k - 1)
        knew = before.get("retrained_on") if before else None
        c, lo = cut(r["tests"].get(s) if s else None, SAFE), cut(r["tests"].get(s) if s else None, LOOSE)
        lrn = learning(cmps.get((k, s)))
        row = table.add_row().cells
        vals = [str(k), day_hm(utc(r["utc"])), f"{knew:,} repos" if knew else "agent's first model",
                f"{r['tests'][s]['compared']:,} {s}" if s else "none",
                f"{c['share']:.1f}%" if c else "", f"{c['hides_shown']} of {c['hides']}" if c else "",
                f"{lo['share']:.1f}%" if lo else "",
                "" if lrn is None else f"{lrn:+.1f} points" if exam_size(cmps.get((k, s))) >= MIN_EXAM
                else f"({lrn:+.1f}, {exam_size(cmps.get((k, s)))} repos)"]
        for cell, v in zip(row, vals):
            cell.text = v
        prev_trained = knew
    for row in table.rows:
        for cell in row.cells:
            for p in cell.paragraphs:
                for run in p.runs:
                    run.font.size = Pt(9)

    # The fixed exam
    scores = read_jsonl(FIXED)
    if scores:
        doc.add_heading("The fixed exam", 1)
        doc.add_paragraph("Every model below sat the same exam: census repos Bolt judged, kept out of all "
                          "training. Curve models were trained from scratch on the earliest verdicts only, "
                          "to see whether more data helps; round models are the hourly ones.")
        head = ["Model", "Learned from", "Exam", "Decides alone (own safe line)", "Slip through",
                "Best possible (5% slip)"]
        ft = doc.add_table(rows=1, cols=len(head))
        ft.style = "Light Grid Accent 1"
        for cell, h in zip(ft.rows[0].cells, head):
            cell.text = h
        curve = sorted((s for s in scores if s["label"].startswith("curve ")), key=lambda s: s["trained_on"])
        for s in curve + [s for s in scores if not s["label"].startswith("curve ")]:
            row = ft.add_row().cells
            for cell, v in zip(row, [s["label"], f"{s['trained_on']:,} repos", f"{s['compared']:,}",
                                     f"{s['decides_alone']:.1f}%", f"{s['slips']} of {s['hides']}",
                                     f"{s['best_share']:.1f}%"]):
                cell.text = v
        for row in ft.rows:
            for cell in row.cells:
                for p in cell.paragraphs:
                    for run in p.runs:
                        run.font.size = Pt(9)

    # Round by round
    doc.add_heading("Round by round", 1)
    prev = None
    for r in rounds:
        k = r.get("round", 0)
        start = utc(r["utc"])
        s = main_source(r)
        doc.add_heading(f"Round {k}, {day_hm(start)}" if k else "Round 0, the agent's own test", 2)
        if k == 0:
            doc.add_paragraph("Before the rounds began, the agent that built the classifier graded it on repos "
                              "Bolt judged after its training, a mix of sampler and census repos. This is the "
                              "starting point.")
        before = by_round.get(k - 1)
        knew = before.get("retrained_on") if before else None
        earlier = by_round.get(k - 2)
        if knew:
            grew = f", {knew - earlier['retrained_on']:,} more than the model before it" if (
                earlier and earlier.get("retrained_on")) else ""
            doc.add_paragraph(f"What it knew: trained at {hm(utc(r['model_trained']))} on {knew:,} repos Bolt "
                              f"had judged{grew}.")
        if prev is not None:
            lo_t = utc(prev["utc"])
            got = [h for h in hours if h.get("end_utc") and lo_t < utc(h["end_utc"]) <= start]
            ps = [p for p in passes if lo_t < p["start"] <= start]
            bits = []
            if got:
                bits.append(f"the intake added {sum(h.get('census', {}).get('added', 0) for h in got):,} census "
                            f"and {sum(h.get('sampler_added', 0) for h in got):,} sampler repos")
            if ps:
                rows = sum(p["rows"] for p in ps)
                bits.append(f"Bolt ran {len(ps)} pass{'es' if len(ps) != 1 else ''} over {rows:,} repos: "
                            f"{sum(p['eligible'] for p in ps):,} shown, {sum(p['ineligible'] for p in ps):,} hidden, "
                            f"{sum(p['thin'] for p in ps):,} too little to judge, "
                            f"{sum(p['failed'] for p in ps):,} without a verdict")
            if bits:
                doc.add_paragraph("Since the last round, " + "; ".join(bits) + ".")
        if k == 2:
            doc.add_paragraph("This is the first exam without near-empty repos: since decision 26 they are "
                              "hidden by a rule and Bolt never judges them, so they cannot be in the exam.")
        if not s:
            doc.add_paragraph("No exam this round: nothing new had been judged by Bolt yet.")
            prev = r
            continue
        for src in [x for x in ("census", "mixed", "sampler") if x in r["tests"]]:
            t = r["tests"][src]
            c, lo = cut(t, SAFE), cut(t, LOOSE)
            if not c:
                continue
            label = {"census": "census repos (random repos from all of GitHub)",
                     "sampler": "sampler repos (10 to 5,000 stars)", "mixed": "repos"}[src]
            hides = t.get("bolt_hides", c["hides"])
            doc.add_paragraph(
                f"The exam: {t['compared']:,} {label}. Bolt hides {hides} of them "
                f"({100 * hides / max(t['compared'], 1):.1f}%).")
            doc.add_paragraph(
                f"Result: at the safe setting it decides {c['share']:.1f}% alone and lets {c['hides_shown']} of "
                f"{c['hides']} hides slip through. At the looser setting, {lo['share']:.1f}% alone and "
                f"{lo['hides_shown']} slip." if lo else
                f"Result: at the safe setting it decides {c['share']:.1f}% alone and lets {c['hides_shown']} of "
                f"{c['hides']} hides slip through.")
            if src == s and prev is not None and main_source(prev):
                pc = cut(prev["tests"][main_source(prev)], SAFE)
                diff = c["share"] - pc["share"]
                doc.add_paragraph(f"Change from round {prev.get('round', 0)}: {pc['share']:.1f}% then, "
                                  f"{c['share']:.1f}% now ({diff:+.1f} points).")
            cmp = cmps.get((k, src))
            if cmp:
                o, n = cut(cmp.get("old"), SAFE), cut(cmp.get("new"), SAFE)
                if o and n:
                    lrn = n["share"] - o["share"]
                    words = ("It is learning: the extra repos made it better." if lrn >= 1 else
                             "It did worse on the same repos. One round like this is noise; several in a row "
                             "would mean more repos are not helping." if lrn <= -1 else
                             "Learning made no real difference this round.")
                    if n["hides_shown"] > o["hides_shown"] + 2:
                        words = ("It decides more alone but also lets more hides slip through, so it got bolder "
                                 "rather than simply better." if lrn >= 1 else
                                 words + " It also lets more hides slip through than before.")
                    if exam_size(cmp) < MIN_EXAM:
                        words = (f"With only {exam_size(cmp)} repos a few repos move this by many points, so it "
                                 f"is left out of the average.")
                    doc.add_paragraph(
                        f"Same exam, both models ({cmp['new']['compared']:,} repos): last round's model decides "
                        f"{o['share']:.1f}% alone with {o['hides_shown']} slips; this round's model "
                        f"{n['share']:.1f}% with {n['hides_shown']} slips. Learning: {lrn:+.1f} points. {words}")
                else:
                    doc.add_paragraph("The same exam replay with both models did not give a result.")
            elif k >= 2:
                doc.add_paragraph("The same exam replay with both models has not run yet.")
        if r.get("retrain_ok") is False:
            doc.add_paragraph("The retraining after this round failed, so the next round reuses this model.")
        prev = r

    doc.add_heading("Notes", 1)
    for text in (
        "Testing only. Bolt here is NVIDIA's hosted trial, whose answers may not be used in production. "
        "A classifier for real use must be retrained on labels from Bolt run on our own machine.",
        "Files: rounds in data/trial/classifier/rounds.jsonl, replays in compare.jsonl, fixed exam scores in "
        "fixed_exam.jsonl, full reports in test_round*.txt, compare_round*.txt and fixed_exam_reports/. "
        "Built by tools/checks/trial_rounds_doc.py.",
    ):
        doc.add_paragraph(text, style="List Bullet")

    tmp = DOC.with_name("Trial Rounds.tmp.docx")
    doc.save(tmp)
    try:
        tmp.replace(DOC)
    except PermissionError:
        tmp.unlink(missing_ok=True)
        return False
    return True


def signature() -> tuple:
    def size(p: Path) -> int:
        return p.stat().st_size if p.exists() else 0
    ps = bolt_passes()
    return (size(ROUNDS), size(COMPARE), size(FIXED), size(INTAKE / "hours.jsonl"), len(ps),
            sum(p["rows"] for p in ps))


def watch(hours: float) -> int:
    end = time.time() + hours * 3600
    last, blocked = None, False
    say(f"rounds doc watcher for {hours} hours")
    while time.time() < end:
        if (CLS / "STOP_ROUNDS_DOC").exists():
            say("STOP_ROUNDS_DOC found; stopping")
            return 0
        try:
            ensure_comparisons()
            sig = signature()
            if sig != last:
                if build():
                    last, blocked = sig, False
                elif not blocked:
                    say("the doc is open in Word; it will update once Word closes it")
                    blocked = True
        except Exception as exc:  # noqa: BLE001
            say(f"failed: {type(exc).__name__}: {exc}")
        time.sleep(60)
    say("hours reached")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build")
    w = sub.add_parser("watch")
    w.add_argument("--hours", type=float, default=14)
    args = ap.parse_args()
    if args.cmd == "build":
        ensure_comparisons()
        ok = build()
        say(f"wrote {DOC}" if ok else "the doc is open in Word; close it and run again")
        return 0
    return watch(args.hours)


if __name__ == "__main__":
    sys.exit(main())
