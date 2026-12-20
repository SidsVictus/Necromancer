"""Trial: put Google's Gemini Decision 2 through the same 3,000-repo fixed exam and compare it with Bolt.

Gemini Decision 2 writes nothing: it scores fixed answers and returns a probability for each. So it gets the
very evidence Bolt reads (the Archivist prompt: steps, rules, repository facts, README) and two questions with
the project's own answers and wording: the repository's kind (project, script_output, catalogue,
personal_or_site, nothing) and its status (MAINTAINED, COMPLETE, ABANDONED, DEAD, GENERATED).

    python tools/checks/trial_gemini_exam.py run            # ask Gemini about every exam repo (resumes)
    python tools/checks/trial_gemini_exam.py run --limit 20 # a small try first
    python tools/checks/trial_gemini_exam.py report         # compare with Bolt's verdicts

Free tier only (the key's project has no billing): 200 requests a minute, 50,000 tokens a minute, 10,000
requests a day. The run paces itself under the token limit and waits out any refusal. Answers go to
data/trial/gemini_exam/answers.jsonl, one line per repo, so a stopped run picks up where it left off.
Testing only: the database is opened read only, nothing is written to it, and nothing reaches the site.
The key is read through the project's own settings and never printed.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter, deque
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from necromancer.agents.archivist import Archivist  # noqa: E402
from necromancer.agents.providers import Env  # noqa: E402
from necromancer.db.models import Repo  # noqa: E402
from necromancer.utils.repo_kind import find_kind_for  # noqa: E402

EXAM = ROOT / "data" / "trial" / "classifier" / "fixed_exam.txt"
DB = ROOT / "data" / "necromancer.db"
OUT = ROOT / "data" / "trial" / "gemini_exam"
ANSWERS = OUT / "answers.jsonl"
REPORT = OUT / "report.txt"
URL = "https://generativelanguage.googleapis.com/v1beta/decisions"
MODEL = "gemini-decision-2"
TPM_BUDGET = 45_000      # free tier allows 50,000 input tokens a minute; keep some room
RPM_BUDGET = 180         # free tier allows 200 requests a minute
SHOW = {"MAINTAINED", "COMPLETE"}

# The project's answers, in the Archivist prompt's own words (src/necromancer/agents/archivist.py).
KINDS = {
    "project": "Software, or something people built by hand for others to use: a library, tool, app, plugin, "
               "hand-built data set or course that a stranger could install, run, build on or learn from.",
    "script_output": "Content a script produces or refreshes: lists of proxies, VPN or IPTV links, blocklists, "
                     "scraped feeds, trending trackers, data dumps, mirrors of data. It stays script_output when "
                     "the script that makes it sits in the same repository.",
    "catalogue": "Links to other people's work: \"awesome\" lists, link collections, star lists.",
    "personal_or_site": "A profile README, one person's dotfiles or machine setup, a student's coursework, or the "
                        "source of one particular website or blog. Software for building websites is a project.",
    "nothing": "An empty or placeholder repository, spam, bait that exists only to be found by search, or a tool "
               "whose purpose is to deceive or steal.",
}
STATUSES = {
    "MAINTAINED": "ELIGIBLE. A project, and people are still developing it.",
    "COMPLETE": "ELIGIBLE. A project that does a bounded job and the job is done. Being old is fine.",
    "ABANDONED": "INELIGIBLE. A project that was heading somewhere useful and stopped part way.",
    "DEAD": "INELIGIBLE. Nothing here to use: a project that is archived, at end of life or replaced by something "
            "else, and every repository of kind personal_or_site or nothing.",
    "GENERATED": "INELIGIBLE. No original work for others: every repository of kind script_output or catalogue.",
}
QUESTIONS = {
    "kind": {"type": "choice", "criteria": KINDS,
             "instructions": "Step 1 above: what is in this repository? Name its kind."},
    "status": {"type": "choice", "criteria": STATUSES,
               "instructions": "Step 2 above: give this repository's status, following every rule above. "
                               "Only a project can be MAINTAINED or COMPLETE."},
}
# The JSON answer format is for writing models; Decision 2 answers through the questions instead.
ANSWER_FORMAT = re.compile(r"Answer with one JSON object.*?(?=REPOSITORY\n)", re.S)


def say(msg: str) -> None:
    print(f"{datetime.now():%H:%M:%S} {msg}", flush=True)


def exam_names() -> list[str]:
    return [l.strip() for l in EXAM.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]


def session() -> Session:
    engine = create_engine(f"sqlite:///file:{DB.as_posix()}?mode=ro&uri=true",
                           connect_args={"check_same_thread": False, "timeout": 60})
    return Session(engine)


def done_names() -> set[str]:
    if not ANSWERS.exists():
        return set()
    return {json.loads(l)["repo"] for l in ANSWERS.read_text(encoding="utf-8").splitlines() if l.strip()}


def ask(key: str, text: str) -> tuple[int, dict]:
    body = json.dumps({"model": MODEL, "input": text, "questions": QUESTIONS}).encode()
    req = urllib.request.Request(URL, data=body, method="POST",
                                 headers={"x-goog-api-key": key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace").replace(key, "<key>")
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"error": {"message": raw[:500]}}
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return 0, {"error": {"message": f"{type(e).__name__}: {e}"}}


def cmd_run(args) -> int:
    key = Env().get("GEMINI_API_KEY")
    if not key:
        say("no GEMINI_API_KEY in .env")
        return 1
    OUT.mkdir(parents=True, exist_ok=True)
    done = done_names()
    todo = [n for n in exam_names() if n not in done]
    if args.limit:
        todo = todo[:args.limit]
    say(f"{len(done)} answered already, {len(todo)} to ask")
    archivist = Archivist(provider=None)
    recent: deque[tuple[float, int]] = deque()   # (time, input tokens) of the last minute's requests
    per_request, asked, failed = 2500, 0, 0
    with session() as s:
        for i in range(0, len(todo), 200):
            batch = todo[i:i + 200]
            repos = {r.full_name: r for r in s.scalars(select(Repo).where(Repo.full_name.in_(batch)))}
            for name in batch:
                repo = repos.get(name)
                if repo is None:
                    say(f"{name}: not in the database, skipped")
                    continue
                text = ANSWER_FORMAT.sub("", archivist._format_prompt(repo))
                while True:
                    now = time.time()
                    while recent and now - recent[0][0] > 60:
                        recent.popleft()
                    if (sum(t for _, t in recent) + per_request <= TPM_BUDGET and len(recent) < RPM_BUDGET):
                        break
                    time.sleep(max(0.5, 60 - (now - recent[0][0])) if recent else 1)
                for attempt in range(8):
                    code, data = ask(key, text)
                    if code in (429, 0) or code >= 500:
                        wait = min(600, 30 * 2 ** attempt)
                        say(f"{name}: HTTP {code} ({str(data.get('error', {}).get('message', ''))[:120]}); "
                            f"waiting {wait}s")
                        time.sleep(wait)
                        continue
                    break
                tokens = int((data.get("usage") or {}).get("total_input_tokens") or per_request)
                recent.append((time.time(), tokens))
                per_request = int(0.8 * per_request + 0.2 * tokens)
                row = {"repo": name, "utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                       "http": code, "tokens": tokens}
                if code == 200:
                    ans = data.get("answers", {})
                    st, kd = ans.get("status", {}), ans.get("kind", {})
                    row |= {"status": st.get("choice"), "status_p": st.get("probabilities"),
                            "kind": kd.get("choice"), "kind_p": kd.get("probabilities"),
                            # the project's hold rule: a "show" the keyword rules disagree with goes to a person
                            "rules_flag": (find_kind_for(repo).label if find_kind_for(repo) else None)}
                    asked += 1
                else:
                    row["error"] = str(data.get("error", data))[:500]
                    failed += 1
                with ANSWERS.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row) + "\n")
                if (asked + failed) % 50 == 0:
                    say(f"{len(done) + asked + failed} of {len(done) + len(todo)} done ({failed} failed); "
                        f"about {per_request} tokens a repo")
    say(f"finished: {asked} answered, {failed} failed this run")
    return 0


def cmd_report(args) -> int:
    rows = [json.loads(l) for l in ANSWERS.read_text(encoding="utf-8").splitlines() if l.strip()]
    rows = {r["repo"]: r for r in rows if r.get("status")}     # the newest answer per repo
    with session() as s:
        bolt = {n: (st.value if hasattr(st, "value") else st, by) for n, st, by in s.execute(
            select(Repo.full_name, Repo.status, Repo.classified_by).where(Repo.full_name.in_(list(rows))))}
    pairs = [(bolt[n][0], r) for n, r in rows.items() if n in bolt]
    lines = [f"Gemini Decision 2 against Bolt on the fixed exam, {datetime.now():%d %b %Y %H:%M}",
             f"Repos answered: {len(pairs)} of {len(exam_names())}", ""]
    same = sum(b == r["status"] for b, r in pairs)
    lines.append(f"Same status as Bolt: {same} of {len(pairs)} ({same / len(pairs):.1%})")
    order = list(STATUSES)
    lines += ["", "Rows: Bolt's status. Columns: Gemini's status.",
              f"{'':12}" + "".join(f"{s[:10]:>11}" for s in order)]
    grid = Counter((b, r["status"]) for b, r in pairs)
    for b in order:
        lines.append(f"{b:12}" + "".join(f"{grid[(b, g)]:>11}" for g in order))

    def show(r: dict, hold: bool) -> bool:
        return r["status"] in SHOW and not (hold and r.get("rules_flag"))

    for hold, title in ((False, "Show or hide, Gemini's answer as it is"),
                        (True, "Show or hide, after the project's hold rule (a show the keyword rules doubt goes "
                               "to a person)")):
        b_show = [b in SHOW for b, _ in pairs]
        g_show = [show(r, hold) for _, r in pairs]
        hides = b_show.count(False)
        leak = sum(g and not b for g, b in zip(g_show, b_show))
        lost = sum(b and not g for g, b in zip(g_show, b_show))
        agree = sum(g == b for g, b in zip(g_show, b_show))
        lines += ["", title,
                  f"  agree with Bolt: {agree} of {len(pairs)} ({agree / len(pairs):.1%})",
                  f"  Bolt hides, Gemini shows: {leak} of {hides} ({leak / max(hides, 1):.1%}; the goal is at most 5%)",
                  f"  Bolt shows, Gemini hides: {lost} of {len(pairs) - hides}"]
    sure = [(b, r) for b, r in pairs if max((r.get("status_p") or {"x": 0}).values()) >= 0.9]
    if sure:
        s_same = sum(b == r["status"] for b, r in sure)
        lines += ["", f"When Gemini is at least 90% sure: {len(sure)} repos ({len(sure) / len(pairs):.1%}), "
                      f"same status as Bolt in {s_same} ({s_same / len(sure):.1%})"]
    judges = Counter(("local" if (bolt[n][1] or "").startswith("local:") else "NVIDIA") for n in rows if n in bolt)
    toks = [r.get("tokens", 0) for r in rows.values()]
    lines += ["", f"Bolt's verdicts here came from: {dict(judges)}",
              f"Input tokens a repo: about {sum(toks) / max(len(toks), 1):,.0f}",
              "", "Bolt is not the truth either: where they disagree, someone has to read the repo to say who is right."]
    text = "\n".join(lines)
    REPORT.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--limit", type=int, default=0, help="ask about at most this many repos")
    sub.add_parser("report")
    args = ap.parse_args()
    return {"run": cmd_run, "report": cmd_report}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
