"""Judge repos with Google's Gemini Decision 2 and write the verdicts into the database.

Gemini Decision 2 writes no text. It scores fixed answers and returns a probability for each, so it is asked
the same two questions as the 3,000-repo exam (tools/checks/trial_gemini_exam.py), over the same evidence
Bolt reads: the repository's kind and its status. This script turns those probabilities into a verdict with
the rules below, writes it into the repo's row, and keeps everything needed to check or undo it.

    python tools/checks/gemini_judge.py run --queue site-pool --dry-run   # sizes and one request, no calls
    python tools/checks/gemini_judge.py run --queue site-pool             # the 4,981 the site shows now
    python tools/checks/gemini_judge.py run --queue hosted-shows          # NVIDIA-hosted Bolt's shows
    python tools/checks/gemini_judge.py run --queue unread                # repos nobody has judged yet
    python tools/checks/gemini_judge.py run --queue unread --limit 50     # a small try first
    python tools/checks/gemini_judge.py calibrate                         # the measurements below, offline
    python tools/checks/gemini_judge.py report                            # what the runs so far decided
    python tools/checks/gemini_judge.py restore --yes                     # undo: put the old verdicts back

Queues. Bolt's hides are not asked again by default: by hand they were right about 98% of the time.
  site-pool     local Bolt said MAINTAINED or COMPLETE (classified_by local:...), the repos the site shows
  hosted-shows  NVIDIA-hosted Bolt said MAINTAINED or COMPLETE (nim:...); hidden from the site today
  bolt-hides    either Bolt said ABANDONED, DEAD or GENERATED; asked only when every Bolt verdict is rechecked
  unread        UNKNOWN and never judged. The project's own checks run first and cost no request: the
                heuristic (archived, deprecated, a link dump) and decision 26 (too little written down).
Each queue goes best-made first (quality_score), so the repos the daily picks would reach first are judged
first. The database is the checkpoint: a judged row leaves its queue, so a stopped run carries on.

Free tier only (the key's project has no billing, so nothing can be charged): 200 requests and 50,000 input
tokens a minute, 10,000 requests a day per project, the day ending at midnight Pacific time. The run keeps
under 180 requests and 45,000 tokens a minute, counts its own requests per Pacific day in quota.json and
stops at --daily-cap (9,500), then waits for the next Pacific day (or exits with --exit-at-cap). A refusal
for the minute is waited out; a refusal for the day waits for the reset. Stop: create
data/trial/gemini_judge/STOP_GEMINI (checked before every request and every few seconds while waiting).

What a verdict writes into the row: status, classified_by "gemini:decision-2", prompt_version
"decisions-v1", reason (the probabilities in words), confidence, analyzed_at, classify_attempts and
last_attempt_at. A held repo gets status UNKNOWN with the reason in reason and last_error, so it is off the
site and out of every queue until a person (or a second model) looks. When the old verdict came from a judge
the site may not show (settings.public_hidden_judges: NVIDIA-hosted, legacy), its summary, category and
audience are cleared too, because the site's card line (epitaph) would otherwise print that judge's words.
Before any row changes, its old verdict fields go to previous_verdicts.jsonl; every answer, with all the
probabilities, goes to answers.jsonl. Both are in data/trial/gemini_judge/.

The key is read through the project's own settings (Env) and never printed; error text has it removed.

HOW THE PROBABILITIES BECOME A VERDICT (measured offline on the exam answers, `calibrate`)
  P(eligible) = P(MAINTAINED) + P(COMPLETE). The two eligible answers split one belief between them, so
  the exam's rule (the single most likely status) hid repos whose eligible share was the larger one, and
  showed repos whose single top answer was COMPLETE while most of the belief said hide.
    show  P(eligible) >= 0.60, and the kind is project, and the keyword rules (repo_kind.py) raise nothing;
          status MAINTAINED or COMPLETE, whichever is likelier
    hide  P(eligible) <  0.40; status from the kind, as the Archivist rules say: script_output or
          catalogue -> GENERATED, personal_or_site or nothing -> DEAD, project -> ABANDONED or DEAD,
          whichever is likelier
    hold  anything else: unsure (0.40 to 0.60), eligible but read as a non-project kind, or eligible but
          doubted by the keyword rules. Never a guess: held repos stay off the site.
  Exam, 3,000 repos (2,891 NVIDIA-hosted Bolt verdicts, 109 local):
    rule                         shows  holds  Bolt-hides shown (goal <= 5%)  hand reads right
    exam rule (top status)         847      0     7 of 259 (2.7%)              24 of 30
    P(eligible) >= 0.50            805      0     5 of 259 (1.9%)              26 of 30
    this script (0.60 / 0.40)      685    226     4 of 259 (1.5%)              23 of 27 decided, 3 held
    (0.60 / 0.50 would hold 120)   685    120     4 of 259 (1.5%)              25 of 29 decided, 1 held
  The 30 hand reads were one reader's calls on the disagreements (weighted to the hard cases, not an
  accuracy rate): 7 should show, 23 should hide. This script shows 4 of them, 3 rightly; the one wrong show
  is a 1-commit toy example at P 0.63. The three it holds are two that should hide and one that should show.
  It still hides three good projects with confidence (P 0.09 to 0.31): no threshold fixes those.
  The hold band is two-sided on purpose: 0.45 against 0.55 is a coin toss either way, and a held repo can
  be looked at again (by a person or a second model) where a hidden one is final.
  Of Bolt's shows, Gemini keeps 24.7% of local Bolt's (24 of 97, a small sample) and 24.8% of hosted
  Bolt's (657 of 2,644), and holds 3.1% and 8.3%. So expect about 1,200 of the 4,981 site repos to stay.
  Kind rule for hides: changes the status of 20 of the 2,089 hides (ABANDONED or GENERATED to DEAD for
  personal, empty and catalogue repos); all of them stay hidden either way.
  The keyword-rule hold raised no extra hold on the exam (85 flagged, none above 0.60): kept as a guard.

WHY THE QUESTIONS ARE THE EXAM'S, WORD FOR WORD
  The Decisions API has no system instruction; per-option descriptions (criteria) are already used for
  every answer; the other question types are yes/no (noul) and score. Google's guide says sibling questions
  shift each other's numbers and that thresholds must be tuned on the production batch shape. The numbers
  above hold only for these two questions over this input, so they are frozen here (a test checks they
  still match the exam). A new or extra question means re-running the exam on a few hundred repos first.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter, deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from sqlalchemy import and_, create_engine, or_, select  # noqa: E402
from sqlalchemy.exc import OperationalError  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402

from necromancer.agents.archivist import Archivist, ArchivistResult, nothing_to_read_result  # noqa: E402
from necromancer.agents.providers import Env  # noqa: E402
from necromancer.config import settings  # noqa: E402
from necromancer.db.models import ELIGIBLE_STATUSES, Repo, RepoStatus  # noqa: E402
from necromancer.utils.heuristic_filter import heuristic_classify, should_skip_llm  # noqa: E402
from necromancer.utils.repo_kind import find_kind_for  # noqa: E402

DB = ROOT / "data" / "necromancer.db"
OUT = ROOT / "data" / "trial" / "gemini_judge"
EXAM_ANSWERS = ROOT / "data" / "trial" / "gemini_exam" / "answers.jsonl"
URL = "https://generativelanguage.googleapis.com/v1beta/decisions"
MODEL = "gemini-decision-2"
JUDGE = "gemini:decision-2"          # classified_by
LABEL = "Gemini Decision 2"
#: --model choices. Each model has its own free limits (200 a minute, 50,000 tokens a minute, 10,000 a day),
#: so each keeps its own day count. Decision 1 matched Decision 2 on 92.6% of show-or-not calls on 244 fresh
#: repos and agreed with the blind reader on 67 of 80 firm calls (Decision 2: 68 of 85), 21 Dec 2026.
MODELS = {"gemini-decision-2": ("gemini:decision-2", "Gemini Decision 2", "quota.json"),
          "gemini-decision-1": ("gemini:decision-1", "Gemini Decision 1", "quota_d1.json")}
QUESTION_SET = "decisions-v1"        # prompt_version: bump if QUESTIONS or the input change
TPM_BUDGET = 45_000                  # free tier: 50,000 input tokens a minute
RPM_BUDGET = 180                     # free tier: 200 requests a minute
DAILY_CAP = 9_500                    # free tier: 10,000 requests a Pacific day
FIRST_GUESS_TOKENS = 2_400           # the exam's 95th percentile; replaced by real counts as they come
SHOW_AT = 0.60
HIDE_BELOW = 0.40
PACIFIC = ZoneInfo("America/Los_Angeles")
QUEUES = ("site-pool", "hosted-shows", "bolt-hides", "unread")
VERDICT_FIELDS = ("status", "classified_by", "prompt_version", "reason", "confidence", "summary", "category",
                  "audience", "analyzed_at", "classify_attempts", "last_error", "last_attempt_at")

# The exam's questions, word for word (the thresholds above were measured on exactly these).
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

# One reader's show (True) or hide (False) calls on 30 exam disagreements, read from the same snapshot both
# judges saw (18 Dec 2026). Weighted to the hard cases, so a check of the rules, not an accuracy rate.
HAND_READS = {
    "Elgismarus/multipy-cli": False, "HAL-halri/NUMER0N": True, "PrathmeshRanjan/story-protocol-analysis": False,
    "carlosechb/EAE_procesamiento_masivo_datos": True, "gfoidl/GitHub-Actions": True,
    "jharttech/sms_dump_to_csv": True, "ndh5178/jungle_w8_minisql_server": False,
    "Phanendra24111/AI-LAB4-Greedy-BFS": False, "Kodak990/mediconnect-hms": False, "yuji9989/sample_app": False,
    "learn-co-students/dsc-4-38-10-rdd-advance-operations-nyc-career-ds-102218": False,
    "cngondo/ngToDo": False, "UmairAhmad125/micro-reddit": False, "Rockie1601/lab9": False,
    "myoneray/hexo": False, "uFelippeSilva/flutter_exercico_receita4": False,
    "nataliabrunelli/progeto-lp-agenciaXYZ": False, "PixelForge20/pixelforge": False,
    "mintlify-atlas/docs-atlas-e61966e7": False, "archiejoseephh/Stitch-Story": False,
    "lrbarca91-collab/IHK_ITSupportAdministration_Projekt": False, "adamjarret/minamp-demo": False,
    "RidwanHerkolade/Iko": False, "ZackaryWelch/Raytracing": False, "MuriloMayer/QuickVote": True,
    "joseph-alakach/LLM-Mafia-Game": True, "The-Shower-Coders/Calculater": False,
    "chicogong/gemini-voice-note": False, "TasnuvaOshin/Retrofit_Advance_GET_PART": True,
    "christopherShepherd/imageInference": False,
}


def say(msg: str) -> None:
    print(f"{datetime.now():%H:%M:%S} {msg}", flush=True)


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Files:
    def __init__(self, out: Path = OUT):
        self.out = out
        self.answers = out / "answers.jsonl"
        self.backup = out / "previous_verdicts.jsonl"
        self.quota = out / "quota.json"
        self.stop = out / "STOP_GEMINI"


# ---------------------------------------------------------------------------
# From probabilities to a verdict
# ---------------------------------------------------------------------------

@dataclass
class Decision:
    verdict: str            # "show", "hide" or "hold"
    status: RepoStatus
    p_eligible: float
    confidence: float
    reason: str


def _top(p: dict) -> str:
    # Ties go to the alphabetically first key, as the API's own scoring does.
    return max(sorted(p), key=lambda k: p[k])


def p_eligible(status_p: dict) -> float:
    return float(status_p.get("MAINTAINED", 0.0)) + float(status_p.get("COMPLETE", 0.0))


def decide(status_p: dict, kind_p: dict, rules_flag: str | None = None,
           show_at: float = SHOW_AT, hide_below: float = HIDE_BELOW) -> Decision:
    """The verdict for one answer. Raises ValueError when an answer is missing or incomplete."""
    if not status_p or set(status_p) != set(STATUSES) or not kind_p or set(kind_p) != set(KINDS):
        raise ValueError(f"incomplete answer: status {sorted(status_p or {})}, kind {sorted(kind_p or {})}")
    p = p_eligible(status_p)
    kind, top = _top(kind_p), _top(status_p)
    facts = (f"P(eligible) {p:.2f}; kind {kind} {kind_p[kind]:.2f}; most likely status {top} "
             f"{status_p[top]:.2f}")
    if p >= show_at:
        if kind != "project":
            return Decision("hold", RepoStatus.UNKNOWN, p, p, f"held for a person: {LABEL} says "
                            f"eligible but reads the kind as {kind}; {facts}")
        if rules_flag:
            return Decision("hold", RepoStatus.UNKNOWN, p, p, f"held for a person: {LABEL} says "
                            f"eligible, the automatic check says this looks like {rules_flag}; {facts}")
        status = RepoStatus.MAINTAINED if status_p["MAINTAINED"] > status_p["COMPLETE"] else RepoStatus.COMPLETE
        return Decision("show", status, p, p, f"{LABEL}: shown, {status.value}; {facts}")
    if p < hide_below:
        if kind in ("script_output", "catalogue"):
            status = RepoStatus.GENERATED
        elif kind in ("personal_or_site", "nothing"):
            status = RepoStatus.DEAD
        else:
            status = RepoStatus.ABANDONED if status_p["ABANDONED"] > status_p["DEAD"] else RepoStatus.DEAD
        return Decision("hide", status, p, 1.0 - p, f"{LABEL}: hidden, {status.value}; {facts}")
    return Decision("hold", RepoStatus.UNKNOWN, p, max(p, 1.0 - p),
                    f"held for a person: {LABEL} is unsure (P(eligible) between {hide_below:.2f} and "
                    f"{show_at:.2f}); {facts}")


def refused_decision(code: int, message: str) -> Decision:
    return Decision("hold", RepoStatus.UNKNOWN, 0.0, 0.0,
                    f"held for a person: {LABEL} would not answer (HTTP {code}: {message[:200]})")


#: The sweep (every public repo, oldest first; stored as source "census-trial") finds mostly coursework,
#: toys and one-off scripts. On the 20 Dec test of 50 sweep repos, 6 of Gemini's 11 shows were those, and
#: 5 of the 6 had 5 commits or fewer, against 2 of the 5 real projects. So a sweep repo that thin is held
#: for a person instead of shown. Star-search repos (source "sampler") are not affected.
SWEEP_SOURCE = "census-trial"
SWEEP_MIN_COMMITS = 6


def rules_flag_for(repo: Repo) -> str | None:
    finding = find_kind_for(repo)
    if finding:
        return f"{finding.label} ({finding.evidence})"
    if getattr(repo, "source", None) == SWEEP_SOURCE and (repo.total_commits or 0) < SWEEP_MIN_COMMITS:
        return f"a sweep find with only {repo.total_commits or 0} commits"
    return None


# ---------------------------------------------------------------------------
# Queues
# ---------------------------------------------------------------------------

def queue_condition(name: str):
    shown = Repo.status.in_([s.value for s in ELIGIBLE_STATUSES])
    if name == "site-pool":
        return and_(Repo.classified_by.like("local:%"), shown)
    if name == "hosted-shows":
        return and_(Repo.classified_by.like("nim:%"), shown)
    if name == "bolt-hides":
        bolt = or_(Repo.classified_by.like("local:%"), Repo.classified_by.like("nim:%"))
        return and_(bolt, Repo.status.in_(["ABANDONED", "DEAD", "GENERATED"]))
    if name == "unread":
        return and_(Repo.status == RepoStatus.UNKNOWN.value, Repo.classified_by.is_(None))
    raise ValueError(f"unknown queue {name!r}; choose from {', '.join(QUEUES)}")


def queue_ids(session: Session, name: str) -> list[int]:
    q = (select(Repo.id).where(queue_condition(name))
         .order_by(Repo.quality_score.is_(None), Repo.quality_score.desc(), Repo.id))
    return list(session.scalars(q))


def in_queue(session: Session, name: str, repo_id: int) -> bool:
    return session.scalar(select(Repo.id).where(Repo.id == repo_id, queue_condition(name))) is not None


def precheck(repo: Repo) -> ArchivistResult | None:
    """The checks the Archivist runs before any model, so a request is never spent on them."""
    h = heuristic_classify(repo)
    if should_skip_llm(h):
        return ArchivistResult(status=h.status, reason="; ".join(h.reasons), heuristic=h,
                               confidence=h.confidence, classified_by="heuristic")
    return nothing_to_read_result(repo, h)


def prompt_text(archivist: Archivist, repo: Repo) -> str:
    return ANSWER_FORMAT.sub("", archivist._format_prompt(repo))


# ---------------------------------------------------------------------------
# Talking to Gemini
# ---------------------------------------------------------------------------

Transport = Callable[[str, bytes, dict, int], "tuple[int, dict]"]


def http_post(url: str, body: bytes, headers: dict, timeout: int) -> tuple[int, dict]:
    req = urllib.request.Request(url, data=body, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"error": {"message": raw[:500]}}
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        return 0, {"error": {"message": f"{type(e).__name__}: {e}"}}


def request_body(text: str) -> dict:
    return {"model": MODEL, "input": text, "questions": QUESTIONS}


def ask(key: str, text: str, transport: Transport = http_post) -> tuple[int, dict]:
    headers = {"x-goog-api-key": key, "Content-Type": "application/json"}
    code, data = transport(URL, json.dumps(request_body(text)).encode(), headers, 120)
    if code != 200 and key:
        data = json.loads(json.dumps(data).replace(key, "<key>"))
    return code, data


def error_text(data: dict) -> str:
    err = data.get("error", data) if isinstance(data, dict) else data
    return str(err.get("message", err) if isinstance(err, dict) else err)


def failure_kind(code: int, data: dict) -> str:
    """retry (wait and ask again), daily (the day's quota is gone), fatal (stop the run), refused (this repo)."""
    if code == 429:
        text = json.dumps(data).lower()
        return "daily" if ("perday" in text or "per day" in text or "requestsperday" in text) else "retry"
    if code == 0 or code >= 500:
        return "retry"
    if code in (401, 403, 404):
        return "fatal"
    return "refused"


def parse_answers(data: dict) -> tuple[dict, dict]:
    ans = data.get("answers") or {}
    return (ans.get("status") or {}).get("probabilities") or {}, (ans.get("kind") or {}).get("probabilities") or {}


# ---------------------------------------------------------------------------
# Pacing and the daily quota
# ---------------------------------------------------------------------------

class Pacer:
    """Keeps the last minute under the token and request budgets."""

    def __init__(self, tpm: int = TPM_BUDGET, rpm: int = RPM_BUDGET, clock=time.time, sleep=time.sleep):
        self.tpm, self.rpm, self.clock, self.sleep = tpm, rpm, clock, sleep
        self.recent: deque[tuple[float, int]] = deque()
        self.estimate = FIRST_GUESS_TOKENS

    def wait(self, stopped: Callable[[], bool]) -> bool:
        while True:
            now = self.clock()
            while self.recent and now - self.recent[0][0] > 60:
                self.recent.popleft()
            if (sum(t for _, t in self.recent) + int(self.estimate * 1.1) <= self.tpm
                    and len(self.recent) < self.rpm):
                return True
            if stopped():
                return False
            self.sleep(min(5.0, max(0.5, 60 - (now - self.recent[0][0])) if self.recent else 1.0))

    def record(self, tokens: int) -> None:
        self.recent.append((self.clock(), tokens))
        self.estimate = int(0.8 * self.estimate + 0.2 * tokens)


class Quota:
    """Requests sent per Pacific day, kept in a file so a restart does not forget them."""

    def __init__(self, path: Path, cap: int, clock=time.time):
        self.path, self.cap, self.clock = path, cap, clock
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        self.day, self.requests = saved.get("day"), int(saved.get("requests") or 0)

    def today(self) -> str:
        return datetime.fromtimestamp(self.clock(), PACIFIC).date().isoformat()

    def _roll(self) -> None:
        if self.day != self.today():
            self.day, self.requests = self.today(), 0

    def left(self) -> int:
        self._roll()
        return max(0, self.cap - self.requests)

    def spend(self, n: int = 1) -> None:
        self._roll()
        self.requests += n
        self._save()

    def exhaust(self) -> None:
        self._roll()
        self.requests = max(self.requests, self.cap)
        self._save()

    def seconds_to_reset(self) -> float:
        now = datetime.fromtimestamp(self.clock(), PACIFIC)
        nxt = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), PACIFIC)
        # In UTC, so a daylight-saving change that night does not skew the wait by an hour.
        return (nxt.astimezone(timezone.utc) - now.astimezone(timezone.utc)).total_seconds() + 120

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"day": self.day, "requests": self.requests}), encoding="utf-8")
        # Windows refuses the swap while another process reads the file (20 Dec: it killed a whole queue).
        for attempt in range(20):
            try:
                os.replace(tmp, self.path)
                return
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(0.5)


def sleep_for(seconds: float, stopped: Callable[[], bool], sleep=time.sleep) -> bool:
    """Sleep in short steps; False as soon as the stop file appears."""
    left = float(seconds)
    while left > 0:
        if stopped():
            return False
        step = min(10.0, left)
        sleep(step)
        left -= step
    return not stopped()


# ---------------------------------------------------------------------------
# Writing rows
# ---------------------------------------------------------------------------

def _plain(value):
    if isinstance(value, datetime):
        return value.isoformat()
    return getattr(value, "value", value)


def snapshot(repo: Repo) -> dict:
    return {f: _plain(getattr(repo, f)) for f in VERDICT_FIELDS}


def hidden_prefixes() -> list[str]:
    return [p.strip() for p in (settings.public_hidden_judges or "").split(",") if p.strip()]


def append_line(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


def _retry_locked(fn, tries: int = 30, sleep=time.sleep):
    for i in range(tries):
        try:
            return fn()
        except OperationalError as e:
            if "locked" not in str(e).lower() or i == tries - 1:
                raise
            sleep(2)


def write_decision(factory, files: Files, repo_id: int, before: dict, decision: Decision, queue: str,
                   now: datetime | None = None) -> str:
    """Write one verdict, after backing up the old one. Returns written, changed or missing."""
    now = now or utcnow()

    def once() -> str:
        with factory() as s:
            repo = s.get(Repo, repo_id)
            if repo is None:
                return "missing"
            current = snapshot(repo)
            if (current["status"], current["classified_by"]) != (before["status"], before["classified_by"]):
                return "changed"
            append_line(files.backup, {"id": repo_id, "repo": repo.full_name, "queue": queue,
                                       "utc": now.isoformat(timespec="seconds"), "before": current})
            held = decision.verdict == "hold"
            repo.status = decision.status.value
            repo.classified_by = JUDGE
            repo.prompt_version = QUESTION_SET
            repo.reason = decision.reason
            repo.confidence = round(decision.confidence, 4)
            if any((before["classified_by"] or "").startswith(p) for p in hidden_prefixes()):
                repo.summary = repo.category = repo.audience = None
            repo.analyzed_at = None if held else now
            repo.classify_attempts = (repo.classify_attempts or 0) + 1
            repo.last_attempt_at = now
            repo.last_error = f"{JUDGE}: {decision.reason}"[:2000] if held else None
            s.commit()
            return "written"

    return _retry_locked(once)


def write_precheck(factory, files: Files, repo_id: int, before: dict, result: ArchivistResult, queue: str) -> bool:
    from necromancer.commands.classify import save_result

    with factory() as s:
        name = s.get(Repo, repo_id).full_name
    append_line(files.backup, {"id": repo_id, "repo": name, "queue": queue,
                               "utc": utcnow().isoformat(timespec="seconds"), "before": before})
    return _retry_locked(lambda: save_result(factory, repo_id, result))


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def rw_factory():
    engine = create_engine(f"sqlite:///{DB.as_posix()}", connect_args={"check_same_thread": False, "timeout": 60})
    return sessionmaker(bind=engine, autoflush=False, autocommit=False)


def ro_factory():
    engine = create_engine(f"sqlite:///file:{DB.as_posix()}?mode=ro&uri=true",
                           connect_args={"check_same_thread": False, "timeout": 60})
    return sessionmaker(bind=engine, autoflush=False, autocommit=False)


def cmd_dry_run(args, factory=None, env=None) -> int:
    factory = factory or ro_factory()
    key = (env or Env()).get("GEMINI_API_KEY")
    print(f"GEMINI_API_KEY present: {'yes' if key else 'no'}")
    with factory() as s:
        for name in QUEUES:
            print(f"queue {name:13} {len(queue_ids(s, name)):>8,} repos")
        ids = queue_ids(s, args.queue)
        if not ids:
            print(f"queue {args.queue} is empty")
            return 0
        repo = s.get(Repo, ids[0])
        print(f"\nFirst repo in {args.queue}: {repo.full_name} (now {_plain(repo.status)}, "
              f"by {repo.classified_by})")
        pre = precheck(repo) if args.queue == "unread" else None
        if pre is not None:
            print(f"Settled without a request: {pre.status.value} by {pre.classified_by}: {pre.reason}")
        print(f"\nPOST {URL}\nheaders: x-goog-api-key: <not shown>, Content-Type: application/json\nbody:")
        print(json.dumps(request_body(prompt_text(Archivist(provider=None), repo)), indent=2, ensure_ascii=False))
    print("\nDry run: no request sent, nothing written.")
    return 0


def cmd_run(args, *, transport: Transport = http_post, factory=None, env=None, files: Files | None = None,
            clock=time.time, sleep=time.sleep) -> int:
    files = files or Files()
    global MODEL, JUDGE, LABEL
    if getattr(args, "model", None):
        MODEL = args.model
        JUDGE, LABEL, quota_name = MODELS[MODEL]
        files.quota = files.out / quota_name
    if args.dry_run:
        return cmd_dry_run(args, None, env)
    if files.stop.exists():
        say(f"{files.stop.name} is there; remove it to run")
        return 0
    key = (env or Env()).get("GEMINI_API_KEY")
    if not key:
        say("no GEMINI_API_KEY in the project settings")
        return 1
    files.out.mkdir(parents=True, exist_ok=True)
    factory = factory or rw_factory()
    with factory() as s:
        ids = queue_ids(s, args.queue)
    shared = ""
    if getattr(args, "half", ""):
        # Two judges on one queue: each takes its own half by id first. After that it helps with the other
        # judge's half from the far end, so a judge that is idle (or whose partner is at its daily cap) keeps
        # working while the two rarely meet; in_queue below skips any repo the other judge already settled.
        want = 0 if args.half == "even" else 1
        mine, other = [i for i in ids if i % 2 == want], [i for i in ids if i % 2 != want]
        ids = mine + ([] if getattr(args, "no_share", False) else other[::-1])
        shared = f" ({args.half} half: {len(mine):,} own" + ("" if getattr(args, "no_share", False)
                                                              else f", then {len(other):,} of the other half from the end") + ")"
    say(f"{LABEL}, queue {args.queue}{shared}: {len(ids):,} repos; show at P(eligible) >= {args.show_at}, hide below "
        f"{args.hide_below}; daily cap {args.daily_cap:,}")
    quota, pacer = Quota(files.quota, args.daily_cap, clock), Pacer(clock=clock, sleep=sleep)
    archivist = Archivist(provider=None)
    stopped = files.stop.exists
    n = Counter()
    i = 0
    cap_said = False
    while i < len(ids):
        if stopped():
            say("stop file found")
            break
        if args.limit and n["asked"] >= args.limit:
            break
        rid = ids[i]
        with factory() as s:
            repo = s.get(Repo, rid)
            if repo is None or not in_queue(s, args.queue, rid):
                n["skipped"] += 1
                i += 1
                continue
            before, name = snapshot(repo), repo.full_name
            pre = precheck(repo) if args.queue == "unread" else None
            text = None if pre else prompt_text(archivist, repo)
            flag = None if pre else rules_flag_for(repo)
        if pre is not None:
            if write_precheck(factory, files, rid, before, pre, args.queue):
                n[f"rule {pre.status.value}"] += 1
            i += 1
            continue
        if quota.left() <= 0:
            if args.exit_at_cap:
                say(f"daily cap reached ({quota.requests:,} requests on {quota.day} Pacific); exiting")
                break
            wait = quota.seconds_to_reset()
            if not cap_said:
                say(f"daily cap reached; waiting {wait / 3600:.1f} h for the next Pacific day")
                cap_said = True
            # Short naps, each followed by a fresh look at the clock: time asleep in a laptop's sleep mode does
            # not count towards a long sleep, so one 16 hour sleep could run far past the reset.
            if not sleep_for(min(wait, 600), stopped, sleep):
                break
            continue
        cap_said = False
        if not pacer.wait(stopped):
            break
        code, data, kind = 0, {}, "retry"
        for attempt in range(8):
            quota.spend()
            code, data = ask(key, text, transport)
            kind = "ok" if code == 200 else failure_kind(code, data)
            if kind != "retry":
                break
            wait = min(600, 30 * 2 ** attempt)
            say(f"{name}: HTTP {code} ({error_text(data)[:120]}); waiting {wait}s")
            if not sleep_for(wait, stopped, sleep):
                break
        if kind == "daily":
            quota.exhaust()
            say(f"{name}: the day's quota is used up (HTTP 429)")
            continue                       # same repo again after the reset
        tokens = int((data.get("usage") or {}).get("total_input_tokens") or pacer.estimate)
        pacer.record(tokens)
        n["asked"] += 1
        line = {"repo": name, "id": rid, "queue": args.queue, "model": MODEL, "utc": utcnow().isoformat(timespec="seconds"),
                "http": code, "tokens": tokens, "before": [before["status"], before["classified_by"]]}
        decision = None
        if kind == "ok":
            status_p, kind_p = parse_answers(data)
            line |= {"status_p": status_p, "kind_p": kind_p}
            try:
                decision = decide(status_p, kind_p, flag, args.show_at, args.hide_below)
            except ValueError as e:
                line["error"] = str(e)
        elif kind == "fatal":
            line["error"] = error_text(data)[:500]
            append_line(files.answers, line)
            say(f"HTTP {code}: {error_text(data)[:200]}; stopping (check the key and the model name)")
            return 2
        elif kind == "refused":
            line["error"] = error_text(data)[:500]
            n["refused in a row"] += 1
            if n["refused in a row"] >= 5:
                append_line(files.answers, line)
                say(f"five refusals in a row (HTTP {code}: {error_text(data)[:200]}); stopping")
                return 2
            decision = refused_decision(code, error_text(data))
        else:
            line["error"] = error_text(data)[:500]
        if kind != "refused":
            n["refused in a row"] = 0
        if decision is not None:
            line |= {"p_eligible": round(decision.p_eligible, 4), "verdict": decision.verdict,
                     "final": decision.status.value}
            outcome = write_decision(factory, files, rid, before, decision, args.queue)
            line["write"] = outcome
            n[decision.verdict if outcome == "written" else outcome] += 1
        else:
            n["failed"] += 1
        append_line(files.answers, line)
        i += 1
        if n["asked"] % 50 == 0:
            say(f"{n['asked']:,} asked: {n['show']} shown, {n['hide']} hidden, {n['hold']} held, "
                f"{n['failed']} failed; about {pacer.estimate:,} tokens a repo; {quota.requests:,} requests "
                f"today (Pacific)")
    say("finished: " + ", ".join(f"{k} {v:,}" for k, v in n.items() if k != "refused in a row"))
    return 0


def cmd_report(args, files: Files | None = None) -> int:
    files = files or Files()
    if not files.answers.exists():
        print("no answers yet")
        return 0
    rows = [json.loads(l) for l in files.answers.read_text(encoding="utf-8").splitlines() if l.strip()]
    by = Counter((r.get("queue"), r.get("verdict") or ("error" if r.get("error") else "none")) for r in rows)
    for (q, v), c in sorted(by.items()):
        print(f"{q:13} {v:6} {c:>8,}")
    toks = [r.get("tokens", 0) for r in rows if r.get("http") == 200]
    if toks:
        print(f"input tokens a repo: about {sum(toks) / len(toks):,.0f}")
    if files.quota.exists():
        print(f"quota: {files.quota.read_text(encoding='utf-8')}")
    return 0


def cmd_restore(args, factory=None, files: Files | None = None) -> int:
    """Put back each row's verdict from before Gemini first changed it, if Gemini's verdict is still there."""
    files = files or Files()
    if not files.backup.exists():
        print("no backup file")
        return 0
    first: dict[int, dict] = {}
    for l in files.backup.read_text(encoding="utf-8").splitlines():
        if l.strip():
            row = json.loads(l)
            if (not args.queue or row.get("queue") == args.queue) and row["id"] not in first:
                first[row["id"]] = row
    factory = factory or (rw_factory() if args.yes else ro_factory())
    restored = 0
    with factory() as s:
        for rid, row in first.items():
            repo = s.get(Repo, rid)
            if repo is None or repo.classified_by != JUDGE:
                continue
            restored += 1
            if args.yes:
                for f, v in row["before"].items():
                    if f in ("analyzed_at", "last_attempt_at") and v:
                        v = datetime.fromisoformat(v)
                    setattr(repo, f, v)
        if args.yes:
            s.commit()
    print(f"{'restored' if args.yes else 'would restore (add --yes)'}: {restored:,} rows")
    return 0


def cmd_sweep_hold(args, factory=None, files: Files | None = None) -> int:
    """Hold the sweep repos Gemini already showed that the sweep rule (rules_flag_for) would now hold."""
    files = files or Files()
    factory = factory or (rw_factory() if args.yes else ro_factory())
    shown = [s.value for s in ELIGIBLE_STATUSES]
    now = utcnow()
    held = 0
    with factory() as s:
        rows = s.scalars(select(Repo).where(Repo.classified_by == JUDGE, Repo.status.in_(shown),
                                            Repo.source == SWEEP_SOURCE)).all()
        for repo in rows:
            if find_kind_for(repo) or (repo.total_commits or 0) >= SWEEP_MIN_COMMITS:
                continue
            held += 1
            if not args.yes:
                continue
            append_line(files.backup, {"id": repo.id, "repo": repo.full_name, "queue": "sweep-hold",
                                       "utc": now.isoformat(timespec="seconds"), "before": snapshot(repo)})
            reason = (f"held for a person: Gemini Decision 2 said shown, but this is a sweep find with only "
                      f"{repo.total_commits or 0} commits; was {repo.reason}")
            repo.status = RepoStatus.UNKNOWN.value
            repo.reason = reason[:2000]
            repo.analyzed_at = None
            repo.last_error = reason[:2000]
        if args.yes:
            s.commit()
    print(f"{'held' if args.yes else 'would hold (add --yes)'}: {held:,} sweep repos")
    return 0


def cmd_calibrate(args, factory=None) -> int:
    """The measurements in the header, from the exam's saved answers. No request, nothing written."""
    rows = {}
    for l in EXAM_ANSWERS.read_text(encoding="utf-8").splitlines():
        r = json.loads(l) if l.strip() else {}
        if r.get("status"):
            rows[r["repo"]] = r
    with (factory or ro_factory())() as s:
        bolt = {n: (_plain(st), by or "") for n, st, by in s.execute(
            select(Repo.full_name, Repo.status, Repo.classified_by).where(Repo.full_name.in_(list(rows))))}
    shown = {"MAINTAINED", "COMPLETE"}
    names = [n for n in rows if n in bolt]
    hides = [n for n in names if bolt[n][0] not in shown]
    print(f"exam repos with a Bolt verdict: {len(names)}; Bolt hides {len(hides)}")
    print(f"{'rule':28} {'shows':>6} {'holds':>6} {'Bolt-hides shown':>18} {'hand right':>11} {'hand held':>10}")

    def line(label, verdict_of):
        v = {n: verdict_of(rows[n]) for n in names}
        leak = sum(v[n] == "show" for n in hides)
        hand = [n for n in HAND_READS if n in v]
        right = sum((v[n] == "show") == HAND_READS[n] for n in hand if v[n] != "hold")
        held = sum(v[n] == "hold" for n in hand)
        print(f"{label:28} {sum(x == 'show' for x in v.values()):>6} {sum(x == 'hold' for x in v.values()):>6} "
              f"{leak:>6} ({leak / len(hides):.1%})     {right:>4} of {len(hand) - held:<3} {held:>6}")
        return v

    line("exam rule (top status)", lambda r: "show" if r["status"] in shown else "hide")
    line("P(eligible) >= 0.50", lambda r: "show" if p_eligible(r["status_p"]) >= 0.5 else "hide")
    for show_at, hide_below in ((0.6, 0.4), (0.7, 0.4), (0.6, 0.5), (0.65, 0.35)):
        v = line(f"script {show_at:.2f} / {hide_below:.2f}",
                 lambda r: decide(r["status_p"], r["kind_p"], r.get("rules_flag"), show_at, hide_below).verdict)
        if (show_at, hide_below) == (SHOW_AT, HIDE_BELOW):
            mine = v
    for judge in ("local:", "nim:"):
        sel = [n for n in names if bolt[n][0] in shown and bolt[n][1].startswith(judge)]
        if sel:
            keep = sum(mine[n] == "show" for n in sel)
            held = sum(mine[n] == "hold" for n in sel)
            print(f"{judge:6} Bolt shows {len(sel):,}: kept {keep} ({keep / len(sel):.1%}), held {held} "
                  f"({held / len(sel):.1%})")
    decided = [decide(rows[n]["status_p"], rows[n]["kind_p"], rows[n].get("rules_flag")) for n in names]
    hidden = [(d, rows[n]) for d, n in zip(decided, names) if d.verdict == "hide"]
    moved = sum(d.status.value != r["status"] and r["status"] not in shown for d, r in hidden)
    print(f"hides: {len(hidden)}; kind rule changed the status of {moved} (all still hidden)")
    flagged = [r for r in rows.values() if r.get("rules_flag")]
    print(f"keyword rules flagged {len(flagged)}; of those at P(eligible) >= {SHOW_AT}: "
          f"{sum(p_eligible(r['status_p']) >= SHOW_AT for r in flagged)}")
    toks = [r.get("tokens", 0) for r in rows.values()]
    print(f"input tokens a repo: about {sum(toks) / len(toks):,.0f}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="ask Gemini about one queue and write the verdicts")
    r.add_argument("--queue", choices=QUEUES, required=True)
    r.add_argument("--limit", type=int, default=0, help="ask about at most this many repos (0 = the whole queue)")
    r.add_argument("--daily-cap", type=int, default=DAILY_CAP, help="requests a Pacific day (free tier: 10,000)")
    r.add_argument("--exit-at-cap", action="store_true", help="exit at the daily cap instead of waiting")
    r.add_argument("--show-at", type=float, default=SHOW_AT)
    r.add_argument("--hide-below", type=float, default=HIDE_BELOW)
    r.add_argument("--dry-run", action="store_true", help="read only: queue sizes and one request, no calls")
    r.add_argument("--model", choices=sorted(MODELS), default="gemini-decision-2")
    r.add_argument("--half", choices=["even", "odd"], default="",
                   help="own half by id first, then help with the other half from the far end")
    r.add_argument("--no-share", action="store_true", help="with --half: never touch the other half")
    sub.add_parser("calibrate", help="measure the verdict rules on the exam's saved answers (offline)")
    sub.add_parser("report", help="what the runs so far decided")
    rs = sub.add_parser("restore", help="put back the verdicts from before Gemini")
    rs.add_argument("--queue", choices=QUEUES)
    rs.add_argument("--yes", action="store_true", help="really write (without it, only count)")
    sh = sub.add_parser("sweep-hold", help="hold sweep repos already shown that have under 6 commits")
    sh.add_argument("--yes", action="store_true", help="really write (without it, only count)")
    return ap


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):     # Windows consoles and logs default to cp1252
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    return {"run": cmd_run, "calibrate": cmd_calibrate, "report": cmd_report, "restore": cmd_restore,
            "sweep-hold": cmd_sweep_hold}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
