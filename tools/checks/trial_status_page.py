"""A live status page for the trial run: repo counts, the hourly intake, Bolt's passes, the classifier rounds.

    python tools/checks/trial_status_page.py            # write data/trial/status.html once
    python tools/checks/trial_status_page.py --watch 30 # rewrite it every 30 seconds

Kept short on purpose (the owner asked for counts, not reading). Messages go in data/trial/notes.json as
a list of {"utc": ..., "kind": "update" | "question" | "done", "text": ...}. The page shows every open
question (a question stays open until it gets "answered": true) and only the newest other note, which the
owner can hide with "Got it". Old notes belong in data/trial/notes_archive.json. The database is opened
read only.

The tab carries a marker: an orange dot (icon and title) while any question is open, a green dot when
something new came in that the owner has not looked at yet (a note, an intake hour, a Bolt pass, a round),
and a plain icon otherwise. "Looked at" means the tab was visible and focused for two seconds; the browser
remembers that in localStorage, so the page's own reloads do not clear the marker.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
from trial_rounds_doc import bolt_passes  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
TRIAL = ROOT / "data" / "trial"
PAGE = TRIAL / "status.html"
DB_PATH = ROOT / "data" / "necromancer.db"
JUDGE_LOG = TRIAL / "judge_new.log"
INTAKE = TRIAL / "intake"
CLASSIFIER = TRIAL / "classifier"
NOTES = TRIAL / "notes.json"
PROGRESS_RE = re.compile(r"\[\s*(\d+)/(\d+)\]")
SAFE, LOOSE = "5% leak cut", "99% cut"
VERDICTS = [("MAINTAINED", "Alive"), ("COMPLETE", "Finished"), ("ABANDONED", "Abandoned"), ("DEAD", "Dead"),
            ("GENERATED", "Bot-made"), ("NOTHING_TO_READ", "Too little to judge"),
            ("NOVERDICT", "No verdict (held for a person, or Bolt failed)"), ("WAITING", "Not judged yet")]
SOURCES = [("sampler", "Sampler"), ("census-trial", "Census")]


def esc(x) -> str:
    return html.escape(str(x))


def n(x) -> str:
    return f"{x:,}"


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def db_query(sql: str, params: tuple = ()) -> list[tuple]:
    try:
        con = sqlite3.connect(f"file:{DB_PATH.as_posix()}?mode=ro", uri=True, timeout=10)
        try:
            return con.execute(sql, params).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return []


def local(utc_text: str | None) -> str:
    if not utc_text:
        return ""
    try:
        dt = datetime.fromisoformat(utc_text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone().strftime("%H:%M")
    except ValueError:
        return utc_text


def tail(path: Path, n_lines: int = 400) -> list[str]:
    if not path.exists():
        return []
    return path.read_text(encoding="utf-8", errors="replace").splitlines()[-n_lines:]


def table(head: list[str], rows: list[list], total: list | None) -> str:
    th = "".join(f"<th>{esc(h)}</th>" for h in head)
    body = "".join("<tr>" + "".join(f"<td>{esc(c)}</td>" for c in r) + "</tr>" for r in rows)
    foot = ("<tfoot><tr>" + "".join(f"<td>{esc(c)}</td>" for c in total) + "</tr></tfoot>") if total else ""
    return f"<table><thead><tr>{th}</tr></thead><tbody>{body}</tbody>{foot}</table>"


def tag(label: str) -> str:
    return f'<span class="tag {"run" if label in ("running", "waiting") else "ok"}">{esc(label)}</span>'


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------

def load_notes() -> list[dict]:
    if not NOTES.exists():
        return []
    try:
        return json.loads(NOTES.read_text(encoding="utf-8"))
    except ValueError:
        return [{"kind": "update", "text": "notes.json could not be read", "utc": ""}]


def open_questions(notes: list[dict]) -> list[dict]:
    return [x for x in notes if x.get("kind") == "question" and not x.get("answered")]


def notes_section(notes: list[dict]) -> str:
    """Open questions, then only the newest other note, which "Got it" hides for good."""
    shown = open_questions(notes)
    others = [x for x in notes if x.get("kind") != "question"]
    if others:
        shown.append(max(others, key=lambda x: x.get("utc", "")))
    items = []
    for x in shown:
        q = x.get("kind") == "question"
        body = "".join(f"<p>{esc(p)}</p>" for p in str(x.get("text", "")).split("\n\n"))
        button = "" if q else f'<button data-dismiss="{esc(x.get("utc", ""))}">Got it</button>'
        items.append(f'<article class="note{" question" if q else ""}"><header><b>'
                     f'{"Question for you" if q else "From Claude"}</b><span>{esc(local(x.get("utc")))}</span>'
                     f"</header>{body}{button}</article>")
    return "".join(items)


def repos_section() -> str:
    rows = db_query(
        "select source, case when status = 'UNKNOWN' and coalesce(classify_attempts, 0) = 0 then 'WAITING' "
        "when status = 'UNKNOWN' then 'NOVERDICT' else status end, count(*) from repos group by 1, 2")
    counts: dict[tuple, int] = {(src, st): c for src, st, c in rows}
    sources = [s for s in SOURCES if any(k[0] == s[0] for k in counts)]
    other = sorted({k[0] for k in counts} - {s[0] for s in SOURCES})
    sources += [(s, str(s).capitalize()) for s in other]
    body = []
    for st, label in VERDICTS:
        vals = [counts.get((src, st), 0) for src, _ in sources]
        if sum(vals):
            body.append([label, *map(n, vals), n(sum(vals))])
    col_totals = [sum(c for (src, _), c in counts.items() if src == s) for s, _ in sources]
    total = ["Total", *map(n, col_totals), n(sum(col_totals))]
    return ("<section><h2>Repos in the database</h2>"
            + table(["Verdict", *[label for _, label in sources], "Total"], body, total) + "</section>")


def last_index(lines: list[str], pred) -> int:
    return max((i for i, l in enumerate(lines) if pred(l)), default=-1)


def intake_section() -> str:
    hours = read_jsonl(INTAKE / "hours.jsonl")
    added = read_jsonl(INTAKE / "added.jsonl")
    # The keeper sends a restarted intake's output to keeper/intake.out, so read whichever log is newer, and
    # call it stopped only if a stop line comes after the latest start line.
    logs = [q for q in (INTAKE / "intake.log", TRIAL / "keeper" / "intake.out") if q.exists()]
    log = tail(max(logs, key=lambda q: q.stat().st_mtime), 200) if logs else []
    stopped = last_index(log, lambda l: "hours reached" in l or "STOP file" in l or "stopping" in l)         > last_index(log, lambda l: "intake for" in l)
    per_hour: dict[int, dict] = {}
    for r in added:
        h = per_hour.setdefault(r.get("hour", 0), {"census": 0, "sampler": 0})
        h["census" if r.get("source") == "census-trial" else "sampler"] += 1
    ends = {h.get("hour"): h.get("end_utc") for h in hours}
    rows, tc, ts = [], 0, 0
    for hour in sorted(per_hour):
        c, s = per_hour[hour]["census"], per_hour[hour]["sampler"]
        tc, ts = tc + c, ts + s
        done = local(ends[hour]) if ends.get(hour) else ("stopped" if stopped else "in progress")
        rows.append([hour, done, n(c), n(s), n(c + s)])
    return (f'<section><h2>New repos from GitHub {tag("stopped" if stopped else "running")}</h2>'
            + table(["Hour", "Finished at", "Census", "Sampler", "Total"], rows,
                    ["Total", "", n(tc), n(ts), n(tc + ts)]) + "</section>")


def bolt_section() -> str:
    passes = bolt_passes()
    if not passes:
        return ""
    lines = tail(JUDGE_LOG, 3000)
    # A loop that ended (laptop shut down) and was started again by the keeper writes new passes after the end line.
    ended = last_index(lines, lambda l: l.startswith("=== loop ended")) > last_index(lines, lambda l: l.startswith("=== pass at"))
    start = max((i for i, l in enumerate(lines) if l.startswith("=== pass at")), default=0)
    current = lines[start:]
    finished = any("failed rows keep their old status" in l for l in current)
    state = "stopped" if ended else ("waiting" if finished else "running")
    rows = []
    tot = dict(rows=0, eligible=0, ineligible=0, thin=0, failed=0)
    for i, p in enumerate(passes, 1):
        last = i == len(passes)
        if last and not finished and not ended:
            m = next((PROGRESS_RE.search(l) for l in reversed(current) if PROGRESS_RE.search(l)), None)
            so_far = f"{int(m.group(1)):,} of {int(m.group(2)):,} so far" if m else "starting"
            rows.append([i, p["start"].astimezone().strftime("%H:%M"), so_far, "", "", "", ""])
            continue
        for k in tot:
            tot[k] += p[k]
        rows.append([i, p["start"].astimezone().strftime("%H:%M"), n(p["rows"]), n(p["eligible"]),
                     n(p["ineligible"]), n(p["thin"]), n(p["failed"])])
    return (f'<section><h2>Bolt judging the new repos {tag(state)}</h2>'
            + table(["Pass", "Started", "Repos read", "Shown", "Hidden", "Too little to judge", "No verdict"],
                    rows, ["Total", "", n(tot["rows"]), n(tot["eligible"]), n(tot["ineligible"]), n(tot["thin"]),
                           n(tot["failed"])]) + "</section>")


def rounds_section() -> str:
    rounds = read_jsonl(CLASSIFIER / "rounds.jsonl")
    if not rounds:
        return ""
    cmps = {(c["round"], c["source"]): c for c in read_jsonl(CLASSIFIER / "compare.jsonl")}
    names = {"census": "census", "sampler": "sampler", "mixed": "mixed"}
    rows, total = [], 0
    for r in rounds:
        for src, t in r.get("tests", {}).items():
            safe, loose = t.get("cuts", {}).get(SAFE, {}), t.get("cuts", {}).get(LOOSE, {})
            c = cmps.get((r.get("round"), src)) or {}
            o = ((c.get("old") or {}).get("cuts") or {}).get(SAFE)
            nw = ((c.get("new") or {}).get("cuts") or {}).get(SAFE)
            learn = f"{nw['share'] - o['share']:+.1f} points" if o and nw else ""
            total += t.get("compared", 0)
            rows.append([r.get("round"), local(r.get("utc")), names.get(src, src), n(t.get("compared", 0)),
                         f"{safe.get('share', 0):.1f}%", f"{safe.get('hides_shown', 0)} of {safe.get('hides', 0)}",
                         f"{loose.get('share', 0):.1f}%", learn])
    retraining = tail(CLASSIFIER / "rounds.log", 1)
    busy = bool(retraining) and "retraining" in retraining[-1]
    return (f'<section><h2>Classifier rounds {tag("running" if busy else "waiting")}</h2>'
            + table(["Round", "Time", "Exam", "Repos", "Decides alone", "Hides slipped", "Looser setting",
                     "Learning"], rows, ["Total", "", "", n(total), "", "", "", ""])
            + '<p class="dim small">Full story, round by round: docs/Trial Rounds.docx</p></section>')


STYLE = """
:root{color-scheme:dark;--bg:#0B100E;--bg2:#111813;--bg3:#19221C;--ink:#F4EAD7;--dim:#BEB6A4;--faint:#8A8676;
--line:rgba(244,234,215,.12);--leaf:#74AD80;--leafb:#9BDBA6;--ember:#D8A65E}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 "Segoe UI",system-ui,sans-serif}
main{max-width:920px;margin:0 auto;padding:28px max(4vw,16px) 50px}
h1{font:500 clamp(28px,4vw,40px)/1.1 Georgia,serif;margin:0 0 4px}
h2{font:500 22px/1.2 Georgia,serif;margin:0 0 10px;display:flex;align-items:center;gap:12px;flex-wrap:wrap}
section{background:var(--bg2);border:1px solid var(--line);border-radius:10px;padding:16px 20px;margin-top:16px}
p{margin:0 0 8px}.dim{color:var(--dim)}.small{font-size:14px}
.tag{font:600 12px/1 "Segoe UI",sans-serif;padding:5px 9px;border-radius:20px;border:1px solid var(--line)}
.tag.run{color:var(--leafb);border-color:var(--leaf)}.tag.ok{color:var(--bg);background:var(--leaf);border-color:var(--leaf)}
table{width:100%;border-collapse:collapse;font-size:15px;margin:4px 0 8px;font-variant-numeric:tabular-nums}
th,td{text-align:right;padding:6px 10px;border-bottom:1px solid var(--line)}
th:first-child,td:first-child{text-align:left;padding-left:0}
th{color:var(--dim);font-weight:600}tfoot td{font-weight:700;border-bottom:none;border-top:2px solid var(--line)}
.note{border-left:3px solid var(--leaf);background:var(--bg3);border-radius:0 8px 8px 0;padding:12px 16px;margin-top:16px}
.note.question{border-left-color:var(--ember)}.note.question b{color:var(--ember)}
.note header{display:flex;justify-content:space-between;gap:12px;margin-bottom:6px}.note header span{color:var(--faint);font-size:13px}
.note button{margin-top:4px;background:none;color:var(--leafb);border:1px solid var(--leaf);border-radius:6px;padding:4px 12px;cursor:pointer;font:600 13px "Segoe UI",sans-serif}
footer{color:var(--faint);font-size:13px;margin-top:20px}
"""


def dot(fill: str | None) -> str:
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
           + (f'<circle cx="32" cy="32" r="28" fill="{fill}"/>' if fill else
              '<circle cx="32" cy="32" r="22" fill="none" stroke="#8A8676" stroke-width="8"/>')
           + "</svg>")
    return "data:image/svg+xml," + quote(svg)


MARK_SCRIPT = """<script>
(function () {
  var SIG = __SIG__, OPEN = __OPEN__, ICONS = __ICONS__, TITLES = __TITLES__;
  var KEY = "necromancer-trial-seen", GONE = "necromancer-trial-dismissed", timer = null;
  function setMark(kind) {
    document.getElementById("fav").href = ICONS[kind];
    document.title = TITLES[kind];
  }
  function refresh() {
    var seen = null;
    try { seen = localStorage.getItem(KEY); } catch (e) {}
    setMark(OPEN > 0 ? "orange" : (seen !== SIG ? "green" : "plain"));
  }
  function maybeSeen() {
    clearTimeout(timer);
    if (!document.hidden && document.hasFocus()) {
      timer = setTimeout(function () {
        try { localStorage.setItem(KEY, SIG); } catch (e) {}
        refresh();
      }, 2000);
    }
  }
  var gone = [];
  try { gone = JSON.parse(localStorage.getItem(GONE) || "[]"); } catch (e) {}
  document.querySelectorAll("[data-dismiss]").forEach(function (b) {
    var note = b.closest("article");
    if (gone.indexOf(b.dataset.dismiss) >= 0) { note.remove(); return; }
    b.addEventListener("click", function () {
      gone.push(b.dataset.dismiss);
      try { localStorage.setItem(GONE, JSON.stringify(gone)); } catch (e) {}
      note.remove();
    });
  });
  refresh();
  maybeSeen();
  document.addEventListener("visibilitychange", maybeSeen);
  window.addEventListener("focus", maybeSeen);
})();
</script>"""


def signature(notes: list[dict]) -> str:
    """Changes only when something worth a look happens, not on every progress tick."""
    intake_log = tail(INTAKE / "intake.log", 6)
    parts = [notes,
             len(read_jsonl(INTAKE / "hours.jsonl")),
             sum(1 for l in tail(JUDGE_LOG, 3000) if "failed rows keep their old status" in l),
             len(read_jsonl(CLASSIFIER / "rounds.jsonl")),
             len(read_jsonl(CLASSIFIER / "compare.jsonl")),
             any("hours reached" in l or "STOP file" in l or "stopping" in l for l in intake_log)]
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]


def build() -> None:
    now = datetime.now().strftime("%d %b, %H:%M")
    notes = load_notes()
    oq = len(open_questions(notes))
    body = notes_section(notes) + repos_section() + intake_section() + bolt_section() + rounds_section()
    icons = {"plain": dot(None), "green": dot("#74AD80"), "orange": dot("#D8A65E")}
    titles = {"plain": "Trial run", "green": "\U0001F7E2 Trial run: something new",
              "orange": "\U0001F7E0 Trial run: question for you"}
    script = (MARK_SCRIPT.replace("__SIG__", json.dumps(signature(notes))).replace("__OPEN__", str(oq))
              .replace("__ICONS__", json.dumps(icons)).replace("__TITLES__", json.dumps(titles)))
    first_title = titles["orange"] if oq else "Trial run"
    page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="30"><title>{esc(first_title)}</title>
<link id="fav" rel="icon" href="{icons['orange'] if oq else icons['plain']}"><style>{STYLE}</style></head>
<body><main><h1>Trial run</h1>
<p class="dim small">Updated {esc(now)}, reloads every 30 seconds.</p>
{body}
<footer>Written by tools/checks/trial_status_page.py from the run's logs and the database (read only).</footer>
</main>{script}</body></html>"""
    TRIAL.mkdir(parents=True, exist_ok=True)
    tmp = PAGE.with_suffix(".tmp")
    tmp.write_text(page, encoding="utf-8")
    tmp.replace(PAGE)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--watch", type=float, default=0, help="rewrite every this many seconds")
    ap.add_argument("--hours", type=float, default=14, help="stop watching after this many hours")
    args = ap.parse_args()
    if not args.watch:
        build()
        return 0
    end = time.time() + args.hours * 3600
    while time.time() < end:
        try:
            build()
        except Exception as exc:  # noqa: BLE001
            print(f"{datetime.now():%H:%M:%S} could not build the page: {type(exc).__name__}: {exc}", flush=True)
        time.sleep(args.watch)
    return 0


if __name__ == "__main__":
    sys.exit(main())
