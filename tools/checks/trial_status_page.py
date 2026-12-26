"""A live status page: repo counts, who judged what today (free checks, classifier, two Gemini judges), card sentences.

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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))

ROOT = Path(__file__).resolve().parents[2]
TRIAL = ROOT / "data" / "trial"
PAGE = TRIAL / "status.html"
DB_PATH = ROOT / "data" / "necromancer.db"
JUDGE_LOG = TRIAL / "judge_new.log"
INTAKE = TRIAL / "intake"
CLASSIFIER = TRIAL / "classifier"
NOTES = TRIAL / "notes.json"
PROGRESS_RE = re.compile(r"\[\s*(\d+)/(\d+)\]")
BOLT_FLOOR = 1700   # repos an hour Bolt should judge at least (local Bolt on this laptop's GPU does about that)
HIDDEN = ("nim:", "legacy")  # verdicts the site may not show (config public_hidden_judges)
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


def table(head: list[str], rows: list[list], total: list | None, scroll: str | None = None) -> str:
    """scroll: an id. The table then sits in a box of fixed height that opens at its newest (last) row."""
    th = "".join(f"<th>{esc(h)}</th>" for h in head)
    body = "".join("<tr>" + "".join(f"<td>{esc(c)}</td>" for c in r) + "</tr>" for r in rows)
    foot = ("<tfoot><tr>" + "".join(f"<td>{esc(c)}</td>" for c in total) + "</tr></tfoot>") if total else ""
    t = f"<table><thead><tr>{th}</tr></thead><tbody>{body}</tbody>{foot}</table>"
    return f'<div class="scroll" data-scroll="{esc(scroll)}">{t}</div>' if scroll else t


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


def per_hour(times: list[datetime], hours: float = 3.0) -> float:
    """Average an hour over the last `hours` hours."""
    now = datetime.now(timezone.utc)
    return sum(1 for t in times if (now - t).total_seconds() <= hours * 3600) / hours


def utc(text: str) -> datetime:
    d = datetime.fromisoformat(str(text).replace("Z", "+00:00").replace(" ", "T"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def tile(label: str, value: str, sub: str, warn: bool = False) -> str:
    return (f'<div class="tile{" warn" if warn else ""}"><span>{esc(label)}</span><b>{esc(value)}</b>'
            f"<small>{esc(sub)}</small></div>")


def gemini_day_start() -> str:
    """UTC time the current Gemini day began (midnight Pacific, 13:30 IST), as the database writes times."""
    from zoneinfo import ZoneInfo
    pt = datetime.now(ZoneInfo("America/Los_Angeles")).replace(hour=0, minute=0, second=0, microsecond=0)
    return pt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def local_day_sql() -> str:
    # Counted over the same day as Gemini's limits; last_attempt_at also covers repos held for a person.
    return f"last_attempt_at >= '{gemini_day_start()}'"
JUDGES = [("Free checks", "kind-rule', 'sieve', 'heuristic"),
          ("Classifier", "classifier:gemini2"),
          ("Gemini Decision 1", "gemini:decision-1"),
          ("Gemini Decision 2", "gemini:decision-2")]


def ago(path: Path) -> str:
    """How long since a log was last written, as a running or stopped tag."""
    if not path.exists():
        return tag("stopped")
    mins = (time.time() - path.stat().st_mtime) / 60
    return tag("running") if mins < 15 else f'<span class="tag ok">idle {int(mins // 60)} h {int(mins % 60)} m</span>'


def quota(name: str) -> int:
    try:
        q = json.loads((TRIAL / "gemini_judge" / name).read_text(encoding="utf-8"))
        from zoneinfo import ZoneInfo  # Gemini's free day runs midnight to midnight Pacific (13:30 IST)
        return q["requests"] if q.get("day") == datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d") else 0
    except (OSError, ValueError, KeyError):
        return 0


def one(sql: str) -> int:
    r = db_query(sql)
    return (r[0][0] or 0) if r else 0


# Every count on the page comes from one grouped pass over the repos table (fast through the index
# ix_repos_status_page on classified_by, status, last_attempt_at), redone at most every DB_EVERY
# seconds: each separate count read the whole 1.5 GB table, and sixteen of them took about 5 minutes.
DB_EVERY = 60
_COUNTS: dict = {"at": 0.0, "rows": []}


def counts() -> list[tuple]:
    if time.time() - _COUNTS["at"] > DB_EVERY or not _COUNTS["rows"]:
        rows = db_query(f"select classified_by, status, coalesce(last_attempt_at >= '{gemini_day_start()}', 0), "
                        "count(*) from repos group by 1, 2, 3")
        if rows:
            _COUNTS.update(at=time.time(), rows=rows)
    return _COUNTS["rows"]


def tally(keep) -> int:
    """Repos whose (classified_by, status, judged since 13:30) pass keep."""
    return sum(c for by, st, today, c in counts() if keep(by, st, bool(today)))


SHOWN = ("MAINTAINED", "COMPLETE")


def site_judge(by: str | None) -> bool:
    return bool(by) and not by.startswith(("nim:", "local:")) and by != "legacy"


def glance_section() -> str:
    total = tally(lambda by, st, today: True)
    waiting = tally(lambda by, st, today: by is None and st == "UNKNOWN")
    shown = tally(lambda by, st, today: st in SHOWN and site_judge(by))
    today = tally(lambda by, st, today: today)
    hours = read_jsonl(INTAKE / "hours.jsonl")[-3:]
    added = [h.get("census", {}).get("added", 0) + h.get("sampler_added", 0) for h in hours]
    rate = f"{sum(added) // len(added):,}" if added else "0"
    return ('<section><div class="tiles">'
            + tile("Repos", n(total), "in the database")
            + tile("Judged", n(total - waiting), "given a verdict")
            + tile("On the site", n(shown), "judged worth showing")
            + tile("Waiting", n(waiting), "not judged yet", warn=waiting > 50_000)
            + tile("Judged since 13:30", n(today), "all judges, the Gemini day")
            + tile("Collector", rate, "new repos an hour (last 3 hours)")
            + "</div></section>")


def judges_section() -> str:
    rows = []
    logs = {"Free checks": TRIAL / "keeper" / "classifier-settle.out", "Classifier": TRIAL / "keeper" / "classifier-settle.out",
            "Gemini Decision 1": TRIAL / "keeper" / "gemini-d1.out", "Gemini Decision 2": TRIAL / "gemini_judge" / "recheck.log"}
    limits = {"Gemini Decision 1": quota("quota_d1.json"), "Gemini Decision 2": quota("quota.json")}
    for label, judge in JUDGES:
        names = set(judge.split("', '"))
        t = tally(lambda by, st, today: by in names and today)
        a = tally(lambda by, st, today: by in names)
        s = tally(lambda by, st, today: by in names and st in SHOWN)
        cap = f"{limits[label]:,} of 9,500" if label in limits else ""
        if label in limits and limits[label] >= 9_500:
            cap = "9,500 of 9,500, waits for 13:30"
        rows.append(f"<tr><td>{esc(label)}</td><td>{n(t)}</td><td>{n(a)}</td><td>{n(s)}</td><td>{cap}</td>"
                    f"<td>{ago(logs[label]) if label != 'Free checks' else ''}</td></tr>")
    bolt = tally(lambda by, st, today: bool(by) and by.startswith(("nim:", "local:")))
    note = (f'<p class="dim small">Bolt\'s old verdicts still to recheck by Decision 2: {n(bolt)}. '
            "Gemini limits reset at 13:30.</p>")
    return ("<section><h2>Judges</h2><table><thead><tr><th>Who</th><th>Since 13:30</th><th>All time</th><th>Shown</th>"
            "<th>Gemini calls</th><th></th></tr></thead><tbody>" + "".join(rows) + "</tbody></table>"
            + note + "</section>")


def sentences_section() -> str:
    done_lines = read_jsonl(TRIAL / "card_writer" / "written.jsonl")
    day = datetime.now().strftime("%Y-%m-%d")
    today = [r for r in done_lines if local_day(r.get("utc")) == day]
    google = sum(1 for r in today if str(r.get("model", "")).startswith("gem"))
    kaggle = sum(1 for r in today if "kaggle" in str(r.get("model", "")))
    kdir = TRIAL / "card_writer_kaggle"
    res = kdir / "reserved.json"
    if (kdir / "STOP_WATCH").exists():
        batch = "stopped after a failed batch; see card_writer_kaggle/STOP_WATCH"
    elif res.exists():
        try:
            r = json.loads(res.read_text(encoding="utf-8"))
            pushed = utc(r.get("pushed")).astimezone()
            try:
                state = json.loads((kdir / "quota.json").read_text(encoding="utf-8")).get("state", "")
            except (OSError, ValueError):
                state = ""
            if state == "queued":
                batch = (f"{len(r.get('names', [])):,} repos sent {pushed:%d %b %H:%M}, "
                         f"waiting for a free Kaggle GPU; saved by itself when done")
            else:
                ends = pushed + timedelta(hours=float(r.get("hours", 8)) + 0.25)
                batch = (f"writing {len(r.get('names', [])):,} since {pushed:%d %b %H:%M}, "
                         f"saved by itself about {ends:%H:%M} or later")
        except ValueError:
            batch = "batch out"
    else:
        batch = "between batches"
    try:
        # Kaggle's own quota, saved by the Kaggle job every 10 minutes (card_writer_kaggle.kaggle_quota).
        q = json.loads((kdir / "quota.json").read_text(encoding="utf-8"))
        used = q["used_h"] + q["reserved_h"]
        resets = utc(q["resets_utc"].replace("T", " ").rstrip("Z")).astimezone()
        batch += (f" · GPU {used:.1f} of {q['total_h']:.0f} h used this week, "
                  f"{max(0.0, q['total_h'] - used):.1f} h left, resets {resets:%a %d %b %H:%M}")
        age = (time.time() - q["checked"]) / 60
        if age > 30:
            batch += f" (checked {age / 60:.0f} h ago)" if age >= 90 else f" (checked {age:.0f} min ago)"
    except (OSError, ValueError, KeyError):
        pass
    rows = [f"<tr><td>Kaggle (Gemma 4 E4B)</td><td>{n(kaggle)}</td><td>{esc(batch)}</td></tr>",
            f"<tr><td>Google (Flash-Lite, Gemma 4)</td><td>{n(google)}</td><td>{ago(TRIAL / 'keeper' / 'cloud-writer.out')}</td></tr>"]
    return ("<section><h2>Card sentences</h2><table><thead><tr><th>Who</th><th>Today</th><th></th></tr></thead>"
            "<tbody>" + "".join(rows) + f"</tbody></table><p class=\"dim small\">Written all time: {n(len(done_lines))}.</p></section>")


def local_day(utc_text) -> str:
    try:
        return utc(utc_text).astimezone().strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return ""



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
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:10px}
.tile{background:var(--bg3);border:1px solid var(--line);border-radius:8px;padding:12px 14px;display:flex;flex-direction:column;gap:2px}
.tile span{color:var(--dim);font-size:13px;font-weight:600}.tile b{font:500 26px/1.2 Georgia,serif;font-variant-numeric:tabular-nums}
.tile small{color:var(--faint);font-size:13px;line-height:1.4}.tile.warn{border-color:var(--ember)}.tile.warn b{color:var(--ember)}
.scroll{max-height:340px;overflow:auto;margin:4px 0 8px;border-bottom:1px solid var(--line)}
.scroll table{margin:0}.scroll thead th{position:sticky;top:0;background:var(--bg2);z-index:1}
.scroll tfoot td{position:sticky;bottom:0;background:var(--bg2)}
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
  document.querySelectorAll("[data-scroll]").forEach(function (box) {
    var key = "necromancer-trial-scroll-" + box.dataset.scroll, saved = null;
    try { saved = JSON.parse(sessionStorage.getItem(key) || "null"); } catch (e) {}
    box.scrollTop = saved && !saved.bottom ? saved.top : box.scrollHeight;
    box.addEventListener("scroll", function () {
      var bottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 4;
      try { sessionStorage.setItem(key, JSON.stringify({top: box.scrollTop, bottom: bottom})); } catch (e) {}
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
    parts = [notes, (TRIAL / "card_writer_kaggle" / "reserved.json").exists()]
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]


def build() -> None:
    now = datetime.now().strftime("%d %b, %H:%M")
    notes = load_notes()
    oq = len(open_questions(notes))
    body = notes_section(notes) + glance_section() + judges_section() + sentences_section()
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
<body><main><h1>Necromancer</h1>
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
