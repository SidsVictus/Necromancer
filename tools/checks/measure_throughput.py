"""How many repos can each model really classify in an hour and in a day?

Sends real Archivist v3 prompts to several models at once, each with its own
rate controller, for hours, and writes down every minute what happened. The
report turns that into repos an hour, repos a day and days to a million.

    python tools/checks/measure_throughput.py run --name day1 --hours 24
    python tools/checks/measure_throughput.py run --name x --hours 1 --models nim=poolside/laguna-xs-2.1
    python tools/checks/measure_throughput.py report --name day1
    python tools/checks/measure_throughput.py selftest

Output goes to data/throughput/NAME/ (minutes.jsonl, answers.jsonl,
limits.jsonl, run.json, plus run.log when started detached). To stop the whole
run, create a file named STOP in that folder. To stop some models only, list
them one per line in STOP_MODELS.txt in that folder. Starting again with the
same name carries on where it left off.

Calls go straight to the provider's HTTP client, so the project's own pacing
is not in the way. The database is opened read only. Keys, headers and request
URLs are never printed or written; for an exception only its type is kept.
"""
from __future__ import annotations

import argparse
import asyncio
import heapq
import json
import math
import os
import random
import re
import shutil
import statistics
import sys
import tempfile
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

DB_PATH = ROOT / "data" / "necromancer.db"
OUT_ROOT = ROOT / "data" / "throughput"

DEFAULT_MODELS = [
    "gemini=gemini-3.5-flash-lite",
    "gemini=gemini-3.1-flash-lite",
    "gemini=gemini-3.6-flash",
    "gemini=gemini-4-hydrogen",
    "nim=nvidia/nemotron-3.5-bolt-e4b",
    "nim=poolside/laguna-xs-2.1",
    "nim=nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
    "nim=nvidia/nemotron-3-ultra-550b-a55b",
    "nim=nvidia/nemotron-3.5-super-vl-120b-a12b",
]

SEED = 20261206
MAX_INFLIGHT = 16
CALL_TIMEOUT = 60.0
PAUSE_CAP = 120.0          # longest pause one 429 can ask for
DEFAULT_PAUSE = 10.0       # pause after a 429 that names no wait
PROBE_GAP = 600.0          # one call every 10 minutes while the daily cap holds
DEAD_PAUSE = 60.0          # after a minute with no success and 5+ failures
DEAD_FAILURES = 5
RAISE = 1.10               # a clean minute raises the target this much
CUT = 0.70                 # a 429 cuts it to this
NEAR_LOW, NEAR_HIGH = 0.85, 1.10   # around a refused rate, take small steps
SMALL_STEP = 0.02
MAX_SOFT_TRIES = 4         # timeouts and 5xx per repo before giving up on it
GAP_FLAG = 180.0           # more than 3 minutes without minute lines


def start_rate(provider: str, model: str) -> float:
    m = model.lower()
    if "bolt" in m:
        return 120.0
    if "laguna" in m:
        return 60.0
    if provider == "gemini":
        return 10.0
    return 40.0


def ceiling_for(provider: str) -> float:
    return 30.0 if provider == "gemini" else 300.0


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def utc_iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_str(t: float) -> str:
    return datetime.fromtimestamp(t).astimezone().strftime("%Y-%m-%d %H:%M:%S %z")


def parse_iso(text: str) -> float:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


_URL = re.compile(r"https?://[^\s\\\"']+", re.I)
_SECRETISH = re.compile(r"(key=\S+|bearer\s+\S+|x-goog-api-key\S*)", re.I)


def clean_text(text: str | None, limit: int | None = None) -> str:
    """Whitespace collapsed, links and anything key-like removed."""
    out = re.sub(r"\s+", " ", text or "").strip()
    out = _URL.sub("[link]", out)
    out = _SECRETISH.sub("[hidden]", out)
    return out[:limit] if limit else out


def _seconds(number: str, unit: str | None) -> float:
    value = float(number)
    unit = (unit or "s").lower()
    return value / 1000.0 if unit == "ms" else value * 60.0 if unit == "m" else value * 3600.0 if unit == "h" else value


def retry_hint(retry_after: str | None, body: str | None) -> float | None:
    """Seconds the provider asks us to wait: Retry-After, Gemini's retryDelay,
    or 'retry in Ns' / 'try again in Ns' in the body."""
    if retry_after:
        try:
            return max(0.0, float(retry_after.strip()))
        except ValueError:
            try:
                from email.utils import parsedate_to_datetime
                return max(0.0, parsedate_to_datetime(retry_after).timestamp() - time.time())
            except Exception:  # noqa: BLE001
                pass
    text = body or ""
    m = re.search(r'"retryDelay"\s*:\s*"([\d.]+)(ms|s|m|h)?"', text)
    if m:
        return _seconds(m.group(1), m.group(2))
    m = re.search(r"(?:retry|try again)\s+in\s+((?:[\d.]+\s*(?:ms|h|m|s))+)", text, re.I)
    if m:
        return sum(_seconds(n, u) for n, u in re.findall(r"([\d.]+)\s*(ms|h|m|s)", m.group(1), re.I))
    m = re.search(r"(?:retry|try again)\s+in\s+([\d.]+)\b", text, re.I)
    if m:
        return float(m.group(1))
    return None


_DAILY = re.compile(r"per[\s_-]?day|daily", re.I)


def is_daily(body: str | None) -> bool:
    return bool(_DAILY.search(body or ""))


def quota_ids(body: str | None) -> list[str]:
    return sorted(set(re.findall(r'"quotaId"\s*:\s*"([^"]+)"', body or "")))


def quota_values(body: str | None) -> list[str]:
    return sorted(set(re.findall(r'"quotaValue"\s*:\s*"?(\d+)"?', body or "")))


def classify_http(status: int, retry_after: str | None, body: str | None) -> dict:
    """What a non-200 answer means for the run."""
    text = body or ""
    if status == 429:
        return {"kind": "429", "http": 429, "hint": retry_hint(retry_after, text),
                "daily": is_daily(text), "body": text}
    if status in (401, 403, 404):
        return {"kind": "auth", "http": status, "problem": f"HTTP {status}: {clean_text(text, 200)}"}
    if status == 408:
        return {"kind": "timeout", "http": status, "problem": "HTTP 408"}
    if status >= 500:
        return {"kind": "server", "http": status, "problem": f"HTTP {status}"}
    return {"kind": "client", "http": status, "problem": f"HTTP {status}: {clean_text(text, 160)}"}


# ---------------------------------------------------------------------------
# Which repo next
# ---------------------------------------------------------------------------

class RepoQueue:
    """The shared shuffled order, one pass after another. Repos refused or
    timed out come back first; repos already answered in this pass are skipped."""

    def __init__(self, order: list[str], answered: set[str] | None = None):
        self.order = order
        self.answered = set(answered or ())
        if len(self.answered & set(order)) >= len(order):
            self.answered = set()
        self.pos = 0
        self.lap = 0
        self.retry: deque[str] = deque()
        self.out: set[str] = set()      # sent, no final answer yet

    def take(self) -> str:
        while self.retry:
            name = self.retry.popleft()
            if name not in self.answered:
                self.out.add(name)
                return name
        for _ in range(2 * len(self.order) + 1):
            if self.pos >= len(self.order):
                self.pos = 0
                self.lap += 1
                self.answered = set()
            name = self.order[self.pos]
            self.pos += 1
            if name in self.answered or name in self.out:
                continue
            self.out.add(name)
            return name
        name = self.order[self.pos % len(self.order)]
        self.pos += 1
        return name

    def done(self, name: str) -> None:
        self.out.discard(name)
        self.answered.add(name)

    def again(self, name: str) -> None:
        self.out.discard(name)
        self.retry.append(name)


# ---------------------------------------------------------------------------
# The rate controller (no I/O, time is passed in, so the selftest can drive it)
# ---------------------------------------------------------------------------

class Controller:
    def __init__(self, provider: str, model: str, order: list[str], now: float, *,
                 start: float | None = None, ceiling: float | None = None,
                 answered: set[str] | None = None, max_inflight: int = MAX_INFLIGHT):
        self.provider = provider
        self.model = model
        self.ceiling = ceiling or ceiling_for(provider)
        self.target = min(start or start_rate(provider, model), self.ceiling)
        self.max_inflight = max_inflight
        self.queue = RepoQueue(order, answered)
        self.refused: float | None = None    # last rate that drew a 429
        self.last_cut = -1e18
        self.pause_until = 0.0
        self.next_send = now
        self.inflight = 0
        self.parked = False
        self.probe_next = 0.0
        self.probe_out = False
        self.stopped: str | None = None      # why it stopped, once it has
        self.finished = False                # last minute line written
        self.usable_since_reset = 0
        self.soft_tries: dict[str, int] = {}
        self.first_line = True
        self.m = self._fresh()

    def _fresh(self) -> dict:
        return {"sent": 0, "ok200": 0, "usable": 0, "bad": 0, "r429": 0, "timeouts": 0, "errors": 0,
                "secs": [], "max_inflight": self.inflight if hasattr(self, "inflight") else 0,
                "slot_limited": False, "paused": False, "notes": [], "cut": False}

    # -- sending -------------------------------------------------------------

    def want_send(self, now: float) -> bool:
        if self.stopped:
            return False
        if self.parked:
            return not self.probe_out and now >= self.probe_next and self.inflight < self.max_inflight
        if now < self.pause_until:
            self.m["paused"] = True
            return False
        if now < self.next_send:
            return False
        if self.inflight >= self.max_inflight:
            self.m["slot_limited"] = True
            return False
        return True

    def sleep_hint(self, now: float) -> float:
        if self.parked:
            wait = self.probe_next - now
        elif now < self.pause_until:
            wait = self.pause_until - now
        else:
            wait = self.next_send - now
        return min(0.5, max(0.02, wait))

    def take(self) -> str:
        return self.queue.take()

    def on_sent(self, now: float) -> tuple[bool, float]:
        probe = self.parked
        if probe:
            self.probe_out = True
            self.probe_next = now + PROBE_GAP
        else:
            interval = 60.0 / self.target
            self.next_send = max(self.next_send, now - interval) + interval
        self.inflight += 1
        self.m["sent"] += 1
        self.m["max_inflight"] = max(self.m["max_inflight"], self.inflight)
        return probe, now

    # -- results -------------------------------------------------------------

    def on_result(self, now: float, tag: tuple[bool, float], name: str, out: dict) -> dict | None:
        """Update the rate and the queue. Returns a row for answers.jsonl, or None."""
        probe, sent_at = tag
        self.inflight = max(0, self.inflight - 1)
        if probe:
            self.probe_out = False
        kind = out["kind"]
        m = self.m
        if kind in ("usable", "bad"):
            m["ok200"] += 1
            if out.get("seconds") is not None:
                m["secs"].append(out["seconds"])
            if kind == "usable":
                m["usable"] += 1
                self.usable_since_reset += 1
            else:
                m["bad"] += 1
            if self.parked and probe:
                self.parked = False
                self.usable_since_reset = 1 if kind == "usable" else 0
                self.next_send = now
                self.pause_until = 0.0
                m["notes"].append("daily cap lifted")
                m["cap_reset"] = utc_iso(now)
            self.queue.done(name)
            self.soft_tries.pop(name, None)
            return {"usable": kind == "usable"}
        if kind == "429":
            m["r429"] += 1
            self.queue.again(name)
            if out.get("daily"):
                if not self.parked:
                    self.parked = True
                    self.probe_next = now + PROBE_GAP
                    m["notes"].append(f"daily cap reached after {self.usable_since_reset} usable")
                    m["cap_hit_after"] = self.usable_since_reset
                return None
            if not self.parked:
                if sent_at > self.last_cut:
                    self.refused = self.target
                    m.setdefault("refused_at", round(self.target, 1))
                    self.target = max(1.0, self.target * CUT)
                    self.last_cut = now
                    m["cut"] = True
                hint = out.get("hint")
                pause = min(PAUSE_CAP, hint if hint is not None else DEFAULT_PAUSE)
                self.pause_until = max(self.pause_until, now + pause)
            return None
        if kind == "auth":
            m["errors"] += 1
            if not self.stopped:
                self.stopped = out.get("problem") or "refused"
                m["notes"].append("stopped: " + self.stopped)
            self.queue.again(name)
            return None
        if kind in ("timeout", "server", "neterr"):
            if kind == "timeout":
                m["timeouts"] += 1
            else:
                m["errors"] += 1
            tries = self.soft_tries.get(name, 0) + 1
            if tries >= MAX_SOFT_TRIES:
                self.soft_tries.pop(name, None)
                self.queue.done(name)
                return {"usable": False, "problem": f"gave up after {tries} tries (last: {out.get('problem') or kind})"}
            self.soft_tries[name] = tries
            self.queue.again(name)
            return None
        # other 4xx: the request itself is wrong for this repo; do not repeat it
        m["errors"] += 1
        self.queue.done(name)
        return {"usable": False, "problem": out.get("problem") or kind}

    # -- each minute ---------------------------------------------------------

    def raise_target(self) -> None:
        t, r = self.target, self.refused
        if r is None:
            new = t * RAISE
        elif t < NEAR_LOW * r:
            new = min(t * RAISE, max(NEAR_LOW * r, t + 0.5))
        elif t < NEAR_HIGH * r:
            new = t + max(0.5, SMALL_STEP * t)
        else:
            new = t * RAISE
        self.target = min(new, self.ceiling)

    def close_minute(self, now: float, minute_start: float, user_stop: str | None = None,
                     partial: bool = False) -> dict:
        m = self.m
        notes = list(m["notes"])
        failures = m["r429"] + m["timeouts"] + m["errors"] + m["bad"]
        if user_stop and not self.stopped:
            self.stopped = user_stop
            notes.append("stopped: " + user_stop)
        if self.parked:
            notes.append("parked for the daily cap")
        if m["slot_limited"]:
            notes.append(f"speed-bound: all {self.max_inflight} slots busy")
        dead = (not self.stopped and not self.parked and m["usable"] == 0 and failures >= DEAD_FAILURES)
        if dead:
            self.pause_until = max(self.pause_until, now + DEAD_PAUSE)
            if not m["cut"]:
                self.target = max(1.0, self.target * CUT)
            notes.append(f"no success and {failures} failures: waiting {DEAD_PAUSE:.0f}s")
        elif (not self.stopped and not self.parked and m["r429"] == 0 and m["usable"] > 0
              and m["usable"] >= m["bad"] and not m["slot_limited"]):
            # a minute of mostly bad answers does not earn a higher rate
            self.raise_target()
        line = {
            "minute": utc_iso(minute_start), "provider": self.provider, "model": self.model,
            "target": round(self.target, 1), "sent": m["sent"], "ok200": m["ok200"], "usable": m["usable"],
            "bad": m["bad"], "r429": m["r429"], "timeouts": m["timeouts"], "errors": m["errors"],
            "median_s": round(statistics.median(m["secs"]), 2) if m["secs"] else None,
            "max_inflight": m["max_inflight"], "parked": self.parked, "speed_bound": m["slot_limited"],
            "note": "; ".join(notes),
        }
        for k in ("cap_hit_after", "cap_reset", "refused_at"):
            if k in m:
                line[k] = m[k]
        if self.stopped:
            line["stopped"] = self.stopped
            self.finished = True
        if partial or self.first_line:
            line["partial"] = True
        self.first_line = False
        self.m = self._fresh()
        return line


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------

def load_jsonl(path: Path) -> list[dict]:
    rows = []
    if not path.exists():
        return rows
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue   # a line cut short by a crash
    return rows


def _limit_key(model: str, body: str) -> str:
    text = re.sub(r"(retry|try again)\s+in\s+[\d.]+\s*\w*", r"\1 in N", body, flags=re.I)
    text = re.sub(r'"retryDelay"\s*:\s*"[^"]*"', '"retryDelay": "N"', text)
    return model + "|" + text


class Writer:
    def __init__(self, out: Path):
        self.out = out
        out.mkdir(parents=True, exist_ok=True)
        self.minutes = (out / "minutes.jsonl").open("a", encoding="utf-8")
        self.answers = (out / "answers.jsonl").open("a", encoding="utf-8")
        self.limits: dict[str, dict] = {}
        for row in load_jsonl(out / "limits.jsonl"):
            self.limits[_limit_key(row.get("model", ""), row.get("body", ""))] = row

    def minute(self, line: dict) -> None:
        self.minutes.write(json.dumps(line, ensure_ascii=False) + "\n")
        self.minutes.flush()

    def answer(self, row: dict) -> None:
        self.answers.write(json.dumps(row, ensure_ascii=False) + "\n")

    def limit(self, now: float, provider: str, model: str, body: str) -> None:
        stored = clean_text(body, 700)
        key = _limit_key(model, stored)
        row = self.limits.get(key)
        if row is None:
            self.limits[key] = {"provider": provider, "model": model, "body": stored,
                                "quota_ids": quota_ids(body), "quota_values": quota_values(body),
                                "daily": is_daily(body), "first_seen": utc_iso(now),
                                "last_seen": utc_iso(now), "count": 1}
        else:
            row["count"] += 1
            row["last_seen"] = utc_iso(now)

    def flush(self) -> None:
        self.answers.flush()
        self.minutes.flush()
        tmp = self.out / "limits.jsonl.tmp"
        with tmp.open("w", encoding="utf-8") as f:
            for row in self.limits.values():
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        os.replace(tmp, self.out / "limits.jsonl")

    def close(self) -> None:
        self.flush()
        self.minutes.close()
        self.answers.close()


# ---------------------------------------------------------------------------
# Real calls
# ---------------------------------------------------------------------------

def load_prompts() -> tuple[list[str], dict[str, str]]:
    """Every repo, Archivist v3 prompt, shuffled with the fixed seed. Read only."""
    import sqlite3

    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session

    from necromancer.agents.archivist import PROMPT_VERSION, Archivist
    from necromancer.db.models import Repo

    assert PROMPT_VERSION == "v3", f"expected the v3 prompt, found {PROMPT_VERSION}"
    uri = f"file:{DB_PATH.as_posix()}?mode=ro"
    engine = create_engine("sqlite://", creator=lambda: sqlite3.connect(uri, uri=True, check_same_thread=False))
    arch = Archivist(provider=None)
    prompts: dict[str, str] = {}
    with Session(engine) as s:
        for repo in s.scalars(select(Repo).order_by(Repo.id)):
            if repo.full_name not in prompts:
                prompts[repo.full_name] = arch._format_prompt(repo)
        s.rollback()
    engine.dispose()
    order = list(prompts)          # by id, then shuffled
    random.Random(SEED).shuffle(order)
    return order, prompts


async def ask(provider, prompt: str) -> dict:
    import httpx

    from necromancer.agents.archivist import parse_answer
    from necromancer.agents.providers import ProviderError
    from necromancer.utils.json_extract import extract_json_object

    try:
        resp = await asyncio.wait_for(provider.client.post(provider._path(), json=provider._payload(prompt)),
                                      CALL_TIMEOUT)
    except (asyncio.TimeoutError, TimeoutError, httpx.TimeoutException):
        return {"kind": "timeout", "problem": "no answer in 60s"}
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        return {"kind": "neterr", "problem": type(exc).__name__}
    if resp.status_code != 200:
        return classify_http(resp.status_code, resp.headers.get("retry-after"), resp.text)

    def bad(problem: str, **extra) -> dict:
        return {"kind": "bad", "http": 200, "problem": problem[:200], **extra}

    try:
        data = resp.json()
    except ValueError:
        return bad("answer was not JSON")
    try:
        text, finish, _tokens = provider._read(data)
    except ProviderError as exc:
        return bad(clean_text(str(exc.args[0]), 160))
    except Exception as exc:  # noqa: BLE001
        return bad(f"unreadable answer ({type(exc).__name__})")
    if not (text or "").strip():
        return bad(f"empty answer (finish reason: {finish or 'none'})")
    try:
        obj = extract_json_object(text, prefer_keys=("status", "verdict"))
    except Exception:  # noqa: BLE001
        return bad("no JSON object in answer")
    try:
        status, problem, extra = parse_answer(obj)
    except Exception as exc:  # noqa: BLE001
        return bad(f"answer would not parse ({type(exc).__name__})")
    verdict = getattr(status, "value", str(status))
    kind_word = str(obj.get("kind") or "")[:40] if isinstance(obj, dict) else ""
    reason = clean_text(str((extra or {}).get("reason") or ""), 200)
    if problem:
        return bad(problem, status=verdict, akind=kind_word, reason=reason)
    return {"kind": "usable", "http": 200, "status": verdict, "akind": kind_word, "reason": reason}


def read_stop_models(path: Path) -> set[str]:
    if not path.exists():
        return set()
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return set()
    return {ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")}


def stop_matches(wanted: set[str], provider: str, model: str) -> bool:
    return bool(wanted & {model, f"{provider}={model}", f"{provider}:{model}"})


def keep_awake(on: bool) -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001 if on else 0x80000000)
    except Exception:  # noqa: BLE001
        pass


def resume_state(out: Path) -> tuple[dict[str, set[str]], dict[str, float]]:
    answered: dict[str, set[str]] = {}
    for row in load_jsonl(out / "answers.jsonl"):
        answered.setdefault(row.get("model", ""), set()).add(row.get("repo", ""))
    targets: dict[str, float] = {}
    for line in load_jsonl(out / "minutes.jsonl"):
        if line.get("target"):
            targets[line.get("model", "")] = float(line["target"])
    return answered, targets


async def run_cmd(args) -> int:
    from necromancer.agents import providers as P

    out = OUT_ROOT / args.name
    out.mkdir(parents=True, exist_ok=True)
    stop_file = out / "STOP"
    if stop_file.exists():
        stop_file.unlink()
        print("removed an old STOP file", flush=True)
    keep_awake(True)
    started = time.time()
    specs = args.models or DEFAULT_MODELS
    run_info_path = out / "run.json"
    earlier = []
    if run_info_path.exists():
        try:
            prev = json.loads(run_info_path.read_text(encoding="utf-8"))
            earlier = prev.get("earlier", []) + [{k: v for k, v in prev.items() if k != "earlier"}]
        except ValueError:
            earlier = []
    info = {"name": args.name, "hours": args.hours, "models": specs, "argv": sys.argv[1:],
            "start_utc": utc_iso(started), "start_local": local_str(started), "pid": os.getpid(),
            "seed": SEED, "max_inflight": MAX_INFLIGHT, "timeout_s": CALL_TIMEOUT, "earlier": earlier}
    run_info_path.write_text(json.dumps(info, indent=1), encoding="utf-8")

    print(f"building prompts from {DB_PATH.name} (read only)...", flush=True)
    order, prompts = load_prompts()
    print(f"{len(order)} prompts ready", flush=True)
    answered, targets = resume_state(out)
    writer = Writer(out)

    ctls: list[Controller] = []
    providers = {}
    now = time.time()
    for spec in specs:
        name, _, model = spec.partition("=")
        name, model = name.strip().lower(), model.strip()
        try:
            prov = P.build_provider(P.load_provider_config(name, model=model))
            if not prov.config.has_key:
                raise P.ProviderConfigError(f"no key for {name}")
        except Exception as exc:  # noqa: BLE001
            msg = clean_text(str(exc), 200) if isinstance(exc, P.ProviderConfigError) else type(exc).__name__
            print(f"cannot start {spec}: {msg}", flush=True)
            writer.minute({"minute": utc_iso(math.floor(now / 60) * 60), "provider": name, "model": model,
                           "target": 0, "sent": 0, "ok200": 0, "usable": 0, "bad": 0, "r429": 0,
                           "timeouts": 0, "errors": 0, "median_s": None, "max_inflight": 0,
                           "parked": False, "speed_bound": False, "note": "could not start: " + msg,
                           "stopped": "could not start: " + msg, "partial": True})
            continue
        start = targets.get(model)
        ctl = Controller(name, model, order, now, start=start, answered=answered.get(model))
        ctls.append(ctl)
        providers[model] = prov
        print(f"{name}:{model} start {ctl.target:.0f}/min, ceiling {ctl.ceiling:.0f}, "
              f"{len(ctl.queue.answered)} already answered", flush=True)

    stop_event = asyncio.Event()
    deadline = started + args.hours * 3600.0
    tasks_by_model: dict[str, set] = {c.model: set() for c in ctls}
    end_reason = ["hours reached"]

    async def call(ctl: Controller, prov, name: str, tag) -> None:
        t0 = time.monotonic()
        try:
            res = await ask(prov, prompts[name])
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            res = {"kind": "neterr", "problem": type(exc).__name__}
        res["seconds"] = round(time.monotonic() - t0, 2)
        t = time.time()
        if res["kind"] == "429" and res.get("body"):
            writer.limit(t, ctl.provider, ctl.model, res["body"])
        row = ctl.on_result(t, tag, name, res)
        if row is not None:
            writer.answer({"t": utc_iso(t), "provider": ctl.provider, "model": ctl.model, "repo": name,
                           "status": res.get("status"), "kind": res.get("akind"),
                           "usable": row["usable"], "problem": row.get("problem") or res.get("problem"),
                           "reason": res.get("reason", "")[:200], "seconds": res["seconds"]})

    async def drive(ctl: Controller) -> None:
        prov = providers[ctl.model]
        pending = tasks_by_model[ctl.model]
        while not stop_event.is_set() and not ctl.stopped:
            t = time.time()
            if ctl.want_send(t):
                name = ctl.take()
                tag = ctl.on_sent(t)
                task = asyncio.create_task(call(ctl, prov, name, tag))
                pending.add(task)
                task.add_done_callback(pending.discard)
                await asyncio.sleep(0)
                continue
            await asyncio.sleep(ctl.sleep_hint(t))

    async def ticker() -> None:
        cur = math.floor(time.time() / 60) * 60
        while True:
            await asyncio.sleep(min(2.0, max(0.05, cur + 60 - time.time())))
            t = time.time()
            if stop_file.exists():
                end_reason[0] = "STOP file"
                stop_event.set()
            if t >= deadline:
                stop_event.set()
            if stop_event.is_set():
                return
            if t >= cur + 60:
                wanted = read_stop_models(out / "STOP_MODELS.txt")
                parts = []
                for ctl in ctls:
                    if ctl.finished:
                        continue
                    user_stop = "named in STOP_MODELS.txt" if stop_matches(wanted, ctl.provider, ctl.model) else None
                    line = ctl.close_minute(t, cur, user_stop=user_stop)
                    writer.minute(line)
                    parts.append(f"{ctl.model.split('/')[-1][:22]}={line['usable']}/{line['target']:.0f}"
                                 + ("P" if line["parked"] else "") + ("S" if line.get("stopped") else ""))
                writer.flush()
                print(f"{local_str(cur)[11:16]} usable/target: " + " ".join(parts), flush=True)
                cur = math.floor(t / 60) * 60

    drivers = [asyncio.create_task(drive(c)) for c in ctls]
    try:
        await ticker()
    finally:
        stop_event.set()
        for d in drivers:
            d.cancel()
        for s in tasks_by_model.values():
            for task in list(s):
                task.cancel()
        await asyncio.gather(*drivers, *(task for s in tasks_by_model.values() for task in list(s)),
                             return_exceptions=True)
        t = time.time()
        for ctl in ctls:
            if not ctl.finished:
                writer.minute(ctl.close_minute(t, math.floor(t / 60) * 60, partial=True))
        writer.close()
        for prov in providers.values():
            try:
                await prov.close()
            except Exception:  # noqa: BLE001
                pass
        info["ended_utc"] = utc_iso(t)
        info["ended_local"] = local_str(t)
        info["end_reason"] = end_reason[0]
        run_info_path.write_text(json.dumps(info, indent=1), encoding="utf-8")
        keep_awake(False)
        print(f"stopped: {end_reason[0]}", flush=True)
    return 0


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def _cap_words(body: str) -> str:
    m = re.search(r"Quota exceeded for metric:.*?(?:retry in [\dhms.]+|(?=\")|$)", body)
    return (m.group(0) if m else body).replace("\\n", " ")[:320].strip()


def summarize(out: Path) -> dict:
    minutes = load_jsonl(out / "minutes.jsonl")
    answers = load_jsonl(out / "answers.jsonl")
    limits = load_jsonl(out / "limits.jsonl")
    by_model: dict[tuple[str, str], list[dict]] = {}
    for line in minutes:
        by_model.setdefault((line.get("provider", "?"), line.get("model", "?")), []).append(line)
    secs: dict[str, list[float]] = {}
    for row in answers:
        # seconds of calls that came back with a 200 (not give-ups or other 4xx)
        if row.get("seconds") is not None and not str(row.get("problem") or "").startswith(("gave up", "HTTP")):
            secs.setdefault(row.get("model", ""), []).append(float(row["seconds"]))
    models = []
    for (prov, model), lines in by_model.items():
        lines.sort(key=lambda ln: ln["minute"])
        # one line per minute stamp (a resumed run can repeat the minute it stopped in)
        merged: dict[float, dict] = {}
        for ln in lines:
            t = parse_iso(ln["minute"])
            if t in merged:
                a = merged[t]
                for k in ("sent", "ok200", "usable", "bad", "r429", "timeouts", "errors"):
                    a[k] = a.get(k, 0) + ln.get(k, 0)
                a["partial"] = True
            else:
                merged[t] = dict(ln)
        stamps = sorted(merged)
        total = sum(merged[t].get("usable", 0) for t in stamps)
        sent = sum(merged[t].get("sent", 0) for t in stamps)
        whole = [t for t in stamps if not merged[t].get("partial")]
        hours: dict[int, list[float]] = {}
        t0 = whole[0] if whole else None
        if t0 is not None:
            for t in whole:
                if t >= t0:
                    hours.setdefault(int((t - t0) // 3600), []).append(t)
        full = {k: sum(merged[t]["usable"] for t in ts) for k, ts in hours.items() if len(ts) >= 60}
        first_hour = full.get(0)
        first_hour_part = None
        if first_hour is None and 0 in hours:
            first_hour_part = (sum(merged[t]["usable"] for t in hours[0]), len(hours[0]))
        caps = [(t, merged[t]["cap_hit_after"]) for t in stamps if "cap_hit_after" in merged[t]]
        resets = [merged[t]["cap_reset"] for t in stamps if merged[t].get("cap_reset")]
        cap_bodies = [r for r in limits if r.get("model") == model and r.get("daily")]
        if len(full) >= 24:
            keys = sorted(full)[:24]
            per_day, basis = sum(full[k] for k in keys), "measured over 24 full hours"
        elif full:
            per_day = statistics.mean(full.values()) * 24
            basis = f"projected from {len(full)} full hour{'s' if len(full) != 1 else ''}"
        elif whole:
            per_day = statistics.mean(merged[t]["usable"] for t in whole) * 1440
            basis = f"projected from {len(whole)} minute{'s' if len(whole) != 1 else ''} (no full hour yet)"
        else:
            per_day, basis = 0.0, "no whole minute yet"
        if caps and len(full) < 24:
            best_cap = max(c for _, c in caps)
            if best_cap and per_day > best_cap:
                per_day = float(best_cap)
                basis += ", held to the daily cap"
        refused = [merged[t]["refused_at"] for t in stamps if merged[t].get("refused_at")]
        speed = sum(1 for t in stamps if merged[t].get("speed_bound"))
        stopped = next((merged[t]["stopped"] for t in reversed(stamps) if merged[t].get("stopped")), None)
        parked = sum(1 for t in stamps if merged[t].get("parked"))
        targets = [merged[t].get("target", 0) for t in stamps]
        if stopped:
            limit = "stopped"
        elif caps:
            limit = "daily cap"
        elif stamps and speed > len(stamps) / 2:
            limit = "its own speed (slots full)"
        elif refused:
            limit = f"429 near {statistics.median(refused):.0f}/min"
        elif targets and max(targets) >= ceiling_for(prov) - 0.01:
            limit = "our ceiling, never refused"
        else:
            limit = "not reached yet"
        sm = secs.get(model, [])
        models.append({
            "provider": prov, "model": model, "minutes": len(stamps), "hours_observed": len(stamps) / 60.0,
            "first_hour": first_hour, "first_hour_part": first_hour_part,
            "best_hour": max(full.values()) if full else None, "worst_hour": min(full.values()) if full else None,
            "full_hours": len(full), "total": total, "sent": sent,
            "usable_share": total / sent if sent else None,
            "per_day": per_day, "basis": basis,
            "days_to_million": (1_000_000 / per_day) if per_day else None,
            "median_s": statistics.median(sm) if sm else None,
            "best_minute": max((merged[t]["usable"] for t in stamps), default=0),
            "r429": sum(merged[t].get("r429", 0) for t in stamps),
            "timeouts": sum(merged[t].get("timeouts", 0) for t in stamps),
            "errors": sum(merged[t].get("errors", 0) for t in stamps),
            "bad": sum(merged[t].get("bad", 0) for t in stamps),
            "caps": [(utc_iso(t), c) for t, c in caps], "resets": resets,
            "cap_words": [_cap_words(r.get("body", "")) + (f" (quotaId {', '.join(r['quota_ids'])})" if r.get("quota_ids") else "")
                          + (f" (quotaValue {', '.join(r['quota_values'])})" if r.get("quota_values") else "")
                          for r in cap_bodies],
            "refused_at": refused, "speed_minutes": speed, "parked_minutes": parked,
            "stopped": stopped, "limit": limit, "max_target": max(targets) if targets else 0,
            "last_target": targets[-1] if targets else 0,
        })
    models.sort(key=lambda r: (r["provider"], -r["per_day"]))
    providers: dict[str, dict] = {}
    for r in models:
        p = providers.setdefault(r["provider"], {"per_day": 0.0, "total": 0, "sent": 0, "models": 0})
        p["per_day"] += r["per_day"]
        p["total"] += r["total"]
        p["sent"] += r["sent"]
        p["models"] += 1
    for p in providers.values():
        p["days_to_million"] = 1_000_000 / p["per_day"] if p["per_day"] else None
    all_stamps = sorted({parse_iso(ln["minute"]) for ln in minutes})
    gaps = [(a, b) for a, b in zip(all_stamps, all_stamps[1:]) if b - a - 60 > GAP_FLAG]
    return {"models": models, "providers": providers, "gaps": gaps,
            "first": all_stamps[0] if all_stamps else None, "last": all_stamps[-1] if all_stamps else None}


def _n(value, fmt="{:,.0f}", none="-") -> str:
    return none if value is None else fmt.format(value)


def render(summary: dict, name: str) -> str:
    out = []
    first, last = summary["first"], summary["last"]
    out.append(f"Throughput run '{name}'")
    if first is not None:
        out.append(f"  minutes from {utc_iso(first)} to {utc_iso(last)} UTC "
                   f"({local_str(first)[:16]} to {local_str(last)[:16]} local)")
    out.append("")
    cols = [("model", 34), ("1st hr", 7), ("best hr", 8), ("worst hr", 8), ("total", 8), ("hours", 6),
            ("repos/day", 10), ("usable%", 8), ("med s", 6), ("days to 1M", 10)]
    head = " ".join(f"{c:<{w}}" if i == 0 else f"{c:>{w}}" for i, (c, w) in enumerate(cols))
    rule = "-" * len(head)
    out += [head, rule]
    prov_seen = None
    for r in summary["models"]:
        if prov_seen is not None and r["provider"] != prov_seen:
            out.append(rule)
        prov_seen = r["provider"]
        first_hr = _n(r["first_hour"]) if r["first_hour"] is not None else (
            f"{r['first_hour_part'][0]}*" if r["first_hour_part"] else "-")
        label = f"{r['provider']}:{r['model']}"
        if len(label) > 34:
            label = label[:33] + "~"
        cells = [label, first_hr, _n(r["best_hour"]), _n(r["worst_hour"]), _n(r["total"]),
                 f"{r['hours_observed']:.1f}", _n(r["per_day"]),
                 _n(100 * r["usable_share"] if r["usable_share"] is not None else None, "{:.0f}%"),
                 _n(r["median_s"], "{:.1f}"), _n(r["days_to_million"], "{:,.1f}")]
        out.append(" ".join(f"{c:<{w}}" if i == 0 else f"{c:>{w}}" for i, (c, (_, w)) in enumerate(zip(cells, cols))))
    out.append(rule)
    for prov, p in summary["providers"].items():
        cells = [f"{prov}: all {p['models']} models", "", "", "", _n(p["total"]), "", _n(p["per_day"]),
                 _n(100 * p["total"] / p["sent"] if p["sent"] else None, "{:.0f}%"), "",
                 _n(p["days_to_million"], "{:,.1f}")]
        out.append(" ".join(f"{c:<{w}}" if i == 0 else f"{c:>{w}}" for i, (c, (_, w)) in enumerate(zip(cells, cols))))
    out.append("")
    if any(r["first_hour"] is None and r["first_hour_part"] for r in summary["models"]):
        out.append("* first hour not complete yet: usable answers so far.")
        out.append("")
    out.append("Per model")
    for r in summary["models"]:
        out.append(f"  {r['provider']}:{r['model']}")
        out.append(f"    repos a day: {_n(r['per_day'])} ({r['basis']})")
        out.append(f"    held back by: {r['limit']}; target now {r['last_target']:.0f}/min, highest {r['max_target']:.0f}/min; "
                   f"best minute {r['best_minute']} usable")
        out.append(f"    calls: {r['sent']:,} sent, {r['total']:,} usable, {r['bad']:,} bad answers, "
                   f"{r['r429']:,} refused (429), {r['timeouts']:,} timed out, {r['errors']:,} other errors")
        if r["refused_at"]:
            out.append(f"    refused at targets of: {', '.join(f'{x:.0f}' for x in r['refused_at'][:12])}"
                       + (" ..." if len(r["refused_at"]) > 12 else "") + " calls a minute")
        if r["speed_minutes"]:
            out.append(f"    speed-bound (all {MAX_INFLIGHT} slots busy) in {r['speed_minutes']} of {r['minutes']} minutes")
        if r["caps"]:
            for when, count in r["caps"]:
                out.append(f"    daily cap reached at {when} UTC ({local_str(parse_iso(when))[:16]} local) "
                           f"after {count:,} usable answers since the run began or the cap last reset")
            out.append("    note: the first count can include quota spent earlier the same day, before this run")
            if r["resets"]:
                out.append("    cap lifted again at: " + ", ".join(
                    f"{w} UTC ({local_str(parse_iso(w))[11:16]} local)" for w in r["resets"]))
            else:
                out.append("    cap not lifted yet (one try every 10 minutes)")
            out.append(f"    parked for the cap in {r['parked_minutes']} minutes")
        for words in r["cap_words"][:2]:
            out.append(f"    provider's words: {words}")
        if r["stopped"]:
            out.append(f"    stopped: {r['stopped']}")
    if summary["gaps"]:
        out.append("")
        out.append("Gaps with no minute lines")
        for a, b in summary["gaps"]:
            out.append(f"  {utc_iso(a + 60)} to {utc_iso(b)} UTC ({(b - a - 60) / 60:.0f} min, "
                       f"{local_str(a + 60)[:16]} to {local_str(b)[:16]} local): PC asleep or process stopped")
    return "\n".join(out)


def report_cmd(args) -> int:
    out = OUT_ROOT / args.name
    if not (out / "minutes.jsonl").exists():
        print(f"no minutes.jsonl in {out}")
        return 1
    print(render(summarize(out), args.name))
    info_path = out / "run.json"
    if info_path.exists():
        info = json.loads(info_path.read_text(encoding="utf-8"))
        print("")
        print(f"run started {info.get('start_local')} (pid {info.get('pid')}, {info.get('hours')} hours asked)"
              + (f", ended {info.get('ended_local')} ({info.get('end_reason')})" if info.get("ended_utc") else ", still running or killed"))
    return 0


# ---------------------------------------------------------------------------
# Selftest: the same controller, writer and report against a fake provider
# ---------------------------------------------------------------------------

GEMINI_MINUTE_BODY = (
    '{ "error": { "code": 429, "message": "You exceeded your current quota, please check your plan and billing '
    'details. For more information on this error, head to: https://aistudio.google.com/docs/rate-limits. \\n* Quota '
    'exceeded for metric: generativelanguage.googleapis.com/generate_content_free_tier_requests, limit: 50, model: '
    'fake-lite, description: Generate content requests per minute limit exceeded on Free Tier.\\nPlease retry in '
    '{secs}s.", "status": "RESOURCE_EXHAUSTED", "details": [ { "@type": "type.googleapis.com/google.rpc.QuotaFailure", '
    '"violations": [ { "quotaMetric": "generativelanguage.googleapis.com/generate_content_free_tier_requests", '
    '"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier", "quotaValue": "50" } ] }, '
    '{ "@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "{whole}s" } ] } }')
GEMINI_DAY_BODY = (
    '{ "error": { "code": 429, "message": "You exceeded your current quota. \\n* Quota exceeded for metric: '
    'generativelanguage.googleapis.com/generate_content_free_tier_requests, limit: 200, model: fake-lite, '
    'description: Generate content requests per day limit exceeded on Free Tier.\\nPlease retry in 9.5s.", '
    '"status": "RESOURCE_EXHAUSTED", "details": [ { "@type": "type.googleapis.com/google.rpc.QuotaFailure", '
    '"violations": [ { "quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier", "quotaValue": "200" } ] } ] } }')
NIM_BODY = '{"status":429,"title":"Too Many Requests"}'


class FakeProvider:
    def __init__(self, rng: random.Random, *, limit: int | None = None, daily: int | None = None,
                 reset_at: float | None = None, latency: float = 2.0, bad_share: float = 0.02,
                 always: int | None = None):
        self.rng = rng
        self.limit, self.daily, self.reset_at = limit, daily, reset_at
        self.latency, self.bad_share, self.always = latency, bad_share, always
        self.window: deque[float] = deque()
        self.day_used = 0
        self.reset_done = False

    def respond(self, now: float) -> tuple[float, dict]:
        if self.always is not None:
            return now + 0.4, classify_http(self.always, None, '{"error":"fake"}')
        if self.reset_at is not None and not self.reset_done and now >= self.reset_at:
            self.day_used, self.reset_done = 0, True
        if self.daily is not None and self.day_used >= self.daily:
            return now + 0.3, classify_http(429, None, GEMINI_DAY_BODY)
        while self.window and self.window[0] <= now - 60:
            self.window.popleft()
        if self.limit is not None and len(self.window) >= self.limit:
            wait = 60 - (now - self.window[0])
            body = GEMINI_MINUTE_BODY.replace("{secs}", f"{wait:.6f}").replace("{whole}", str(int(wait)))
            return now + 0.3, classify_http(429, None, body)
        lat = self.latency * (0.6 + 0.8 * self.rng.random())
        if lat >= CALL_TIMEOUT:
            return now + CALL_TIMEOUT, {"kind": "timeout", "problem": "no answer in 60s"}
        self.window.append(now)
        self.day_used += 1
        if self.rng.random() < self.bad_share:
            return now + lat, {"kind": "bad", "http": 200, "problem": "answer has no status", "seconds": lat}
        return now + lat, {"kind": "usable", "http": 200, "status": "MAINTAINED", "akind": "tool",
                           "reason": "fake", "seconds": lat}


def simulate(ctl: Controller, fake: FakeProvider, start: float, minutes: float, writer: Writer | None = None,
             sleep: tuple[float, float] | None = None, dt: float = 0.1) -> list[dict]:
    """Drive the controller on a fake clock. ``sleep`` = (from, to) seconds after
    start during which the PC is asleep: nothing runs and no lines are written."""
    now, end = start, start + minutes * 60
    heap: list = []
    seq = 0
    cur = math.floor(start / 60) * 60
    lines: list[dict] = []
    while now < end and not ctl.finished:
        if sleep and start + sleep[0] <= now < start + sleep[1]:
            now = start + sleep[1]
            cur = math.floor(now / 60) * 60
            continue
        while heap and heap[0][0] <= now:
            t, _s, tag, name, res = heapq.heappop(heap)
            if res["kind"] == "429" and writer:
                writer.limit(t, ctl.provider, ctl.model, res["body"])
            row = ctl.on_result(t, tag, name, res)
            if row is not None and writer:
                writer.answer({"t": utc_iso(t), "provider": ctl.provider, "model": ctl.model, "repo": name,
                               "status": res.get("status"), "kind": res.get("akind"), "usable": row["usable"],
                               "problem": row.get("problem") or res.get("problem"),
                               "reason": res.get("reason", ""), "seconds": round(res.get("seconds") or 0.3, 2)})
        if now >= cur + 60:
            line = ctl.close_minute(now, cur)
            lines.append(line)
            if writer:
                writer.minute(line)
            cur = math.floor(now / 60) * 60
        while ctl.want_send(now):
            name = ctl.take()
            tag = ctl.on_sent(now)
            t, res = fake.respond(now)
            res = dict(res)
            res.setdefault("seconds", round(t - now, 2))
            heapq.heappush(heap, (t, seq, tag, name, res))
            seq += 1
        now += dt
    return lines


def selftest_cmd(_args) -> int:
    fails: list[str] = []

    def check(ok: bool, label: str, detail: str = "") -> None:
        print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"  [{detail}]" if detail else ""), flush=True)
        if not ok:
            fails.append(label)

    order = [f"owner/repo{i}" for i in range(500)]
    start = datetime(2026, 12, 6, 0, 0, 30, tzinfo=timezone.utc).timestamp()
    tmp = Path(tempfile.mkdtemp(prefix="throughput_selftest_"))
    try:
        print("429 reading")
        check(retry_hint("7", None) == 7.0, "Retry-After header in seconds")
        b = GEMINI_MINUTE_BODY.replace("{secs}", "6.080761801").replace("{whole}", "6")
        check(abs((retry_hint(None, b) or 0) - 6.0) < 0.01, "Gemini retryDelay read", str(retry_hint(None, b)))
        check(abs((retry_hint(None, "Please retry in 34.95864318s.") or 0) - 34.958) < 0.01, "'retry in Ns' read")
        check(retry_hint(None, "try again in 1.5m") == 90.0, "'try again in 1.5m' read")
        check(abs((retry_hint(None, "Please retry in 3h21m34.2s.") or 0) - 12094.2) < 0.01,
              "'retry in 3h21m34.2s' read", str(retry_hint(None, "Please retry in 3h21m34.2s.")))
        check(clean_text("See https://a.b/c.\\nPlease retry in 5s.") == "See [link].\\nPlease retry in 5s."
              or "Please retry" in clean_text("See https://a.b/c.\\nPlease retry in 5s."),
              "a link does not swallow the words after it")
        check(retry_hint(None, NIM_BODY) is None, "NIM body names no wait")
        check(not is_daily(b), "per-minute Gemini 429 is not daily")
        check(is_daily(GEMINI_DAY_BODY), "per-day Gemini 429 is daily")
        check(not is_daily(NIM_BODY), "NIM 429 is not daily")
        check(quota_ids(GEMINI_DAY_BODY) == ["GenerateRequestsPerDayPerProjectPerModel-FreeTier"], "quotaId pulled out")
        c = clean_text("x https://host/p?key=abc Bearer abc.def key=zzz", 200)
        check("key=" not in c and "Bearer" not in c and "http" not in c, "links and key-like text removed", c)
        check(classify_http(401, None, "no")["kind"] == "auth" and classify_http(404, None, "")["kind"] == "auth",
              "401 and 404 stop a model")
        check(classify_http(503, None, "")["kind"] == "server" and classify_http(400, None, "")["kind"] == "client",
              "5xx retried, other 4xx not")
        check(stop_matches({"nim=a/b"}, "nim", "a/b") and stop_matches({"a/b"}, "nim", "a/b")
              and not stop_matches({"a/c"}, "nim", "a/b"), "STOP_MODELS names match")

        print("controller against a fake limit of 50 a minute (3 simulated hours, one sleep)")
        out_a = tmp / "a"
        w = Writer(out_a)
        ctl = Controller("gemini", "fake-50", order, start, start=40, ceiling=300)
        lines = simulate(ctl, FakeProvider(random.Random(1), limit=50), start, 190, writer=w, sleep=(100 * 60, 112 * 60))
        w.close()
        settled = [ln for ln in lines[40:] if not ln.get("partial")]
        use = [ln["usable"] + ln["bad"] for ln in settled]
        mean_use = statistics.mean(use)
        med_t = statistics.median(ln["target"] for ln in settled)
        sent = sum(ln["sent"] for ln in settled)
        refused = sum(ln["r429"] for ln in settled)
        check(40 <= mean_use <= 50, "settles a little under 50 a minute", f"mean answered/min {mean_use:.1f}")
        # answers are counted when they come back, the fake counts when sent: allow 2 of skew
        check(max(use) <= 52, "never more than the limit in a minute", f"max {max(use)}")
        check(40 <= med_t <= 55, "target settles near the limit", f"median target {med_t:.1f}")
        check(refused / max(1, sent) < 0.08, "few refusals once settled", f"{refused} of {sent}")
        check(lines[1]["target"] > lines[0]["target"] or lines[0]["r429"] > 0, "a clean minute raises the target")

        print("daily cap of 200 that resets two hours in")
        out_b = tmp / "b"
        w = Writer(out_b)
        ctl = Controller("gemini", "fake-cap", order, start, start=10, ceiling=30)
        lines_b = simulate(ctl, FakeProvider(random.Random(2), limit=15, daily=200, reset_at=start + 7200, bad_share=0.0),
                           start, 200, writer=w)
        w.close()
        hits = [ln["cap_hit_after"] for ln in lines_b if "cap_hit_after" in ln]
        resets = [ln["cap_reset"] for ln in lines_b if ln.get("cap_reset")]
        parked = [ln for ln in lines_b if ln["parked"]]
        check(len(hits) == 2 and all(195 <= h <= 200 for h in hits), "cap found, with the count before it", str(hits))
        reset_t = parse_iso(resets[0]) if resets else 0
        check(bool(resets) and 0 <= reset_t - (start + 7200) <= PROBE_GAP + 5, "reset time found within 10 minutes",
              resets[0] if resets else "none")
        held = [ln for prev, ln in zip(lines_b, lines_b[1:]) if prev["parked"] and ln["parked"]]
        probes = sum(ln["sent"] for ln in held)
        check(bool(held) and max(ln["sent"] for ln in held) <= 1 and probes <= len(held) / 10 + 2,
              "one try every 10 minutes while parked", f"{probes} tries in {len(held)} parked minutes")
        check(all("parked for the daily cap" in ln["note"] for ln in parked), "parked minutes say so")
        flash = [ln for ln in lines_b[20:110] if not ln["parked"]]
        if flash:
            check(max(ln["usable"] for ln in flash) <= 15, "a 15 a minute limit is never passed")

        print("slow model, all 16 slots busy")
        ctl = Controller("nim", "fake-slow", order, start, start=120)
        lines_c = simulate(ctl, FakeProvider(random.Random(3), latency=30.0, bad_share=0.0), start, 20)
        rate = statistics.mean(ln["usable"] for ln in lines_c[3:])
        check(26 <= rate <= 38, "speed-bound rate is about 16 slots / 30 s", f"{rate:.1f}/min")
        check(all(ln["speed_bound"] for ln in lines_c[3:]), "speed limit recorded each minute")

        print("mostly bad answers")
        ctl = Controller("nim", "fake-bad", order, start, start=40)
        lines_f = simulate(ctl, FakeProvider(random.Random(6), bad_share=0.96), start, 10)
        check(max(ln["target"] for ln in lines_f) <= 40, "mostly bad answers do not raise the rate",
              f"highest target {max(ln['target'] for ln in lines_f)}")

        print("bad key and dead model")
        ctl = Controller("nim", "fake-401", order, start, start=120)
        lines_d = simulate(ctl, FakeProvider(random.Random(4), always=401), start, 5)
        check(bool(ctl.stopped) and "401" in ctl.stopped and len(lines_d) == 1, "401 stops the model at once", ctl.stopped or "")
        check(sum(ln["sent"] for ln in lines_d) <= MAX_INFLIGHT, "few calls before stopping")
        ctl = Controller("nim", "fake-500", order, start, start=40)
        lines_e = simulate(ctl, FakeProvider(random.Random(5), always=500), start, 30)
        total_e = sum(ln["sent"] for ln in lines_e)
        waits = sum(1 for ln in lines_e if "waiting 60s" in ln["note"])
        check(total_e < 300 and waits >= 3, "a dead model costs little", f"{total_e} calls in 30 min, {waits} waits")

        print("resume carries on from the repos not yet answered")
        answered = {row["repo"] for row in load_jsonl(out_a / "answers.jsonl")}
        q = RepoQueue(order, answered)
        nxt = [q.take() for _ in range(5)]
        check(all(n not in answered for n in nxt) or len(answered) >= len(order), "skips answered repos")

        print("report maths")
        s = summarize(out_a)
        r = s["models"][0]
        whole = [ln for ln in lines if not ln.get("partial")]
        t0 = parse_iso(whole[0]["minute"])
        first = sum(ln["usable"] for ln in whole if t0 <= parse_iso(ln["minute"]) < t0 + 3600)
        check(r["first_hour"] == first, "first hour adds up", f"{r['first_hour']} vs {first}")
        check(r["best_hour"] >= r["worst_hour"], "best hour at least the worst")
        check(r["total"] == sum(ln["usable"] for ln in lines), "total usable adds up")
        hrs = {}
        for ln in whole:
            k = int((parse_iso(ln["minute"]) - t0) // 3600)
            hrs.setdefault(k, []).append(ln["usable"])
        fulls = [sum(v) for v in hrs.values() if len(v) >= 60]
        want = statistics.mean(fulls) * 24
        check(abs(r["per_day"] - want) < 0.01 and "projected from" in r["basis"], "repos a day projected from full hours",
              f"{r['per_day']:.0f} ({r['basis']})")
        check(abs(r["days_to_million"] - 1_000_000 / want) < 1e-6, "days to a million", f"{r['days_to_million']:.1f}")
        check(len(s["gaps"]) == 1, "sleep gap found", str([(utc_iso(a), utc_iso(b)) for a, b in s["gaps"]]))
        text = render(s, "selftest-a")
        check("PC asleep or process stopped" in text, "gap flagged in the report")
        sb = summarize(out_b)
        rb = sb["models"][0]
        text_b = render(sb, "selftest-b")
        check([c for _, c in rb["caps"]] == hits and len(hits) == 2 and bool(rb["resets"]),
              "report shows the cap and the reset",
              f"{rb['caps']} {rb['resets']}")
        check(any("per day" in w for w in rb["cap_words"]), "cap shown in the provider's words",
              rb["cap_words"][0][:90] if rb["cap_words"] else "none")
        check(rb["per_day"] <= 200 and "daily cap" in rb["basis"], "repos a day held to the cap",
              f"{rb['per_day']:.0f} ({rb['basis']})")
        check(rb["limit"] == "daily cap", "limit named as the daily cap")
        for f in (out_a, out_b):
            for p in f.iterdir():
                body = p.read_text(encoding="utf-8")
                if any(x in body for x in ("key=", "Bearer", "x-goog-api-key", "http://", "https://")):
                    fails.append(f"secret-like text in {p.name}")
                    print(f"  FAIL  secret-like text in {p.name}")
        print("")
        print(text_b)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("")
    if fails:
        print(f"SELFTEST FAILED: {len(fails)} check(s): " + "; ".join(fails))
        return 1
    print("selftest passed")
    return 0


# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="measure for some hours")
    run.add_argument("--name", required=True)
    run.add_argument("--hours", type=float, required=True)
    run.add_argument("--models", nargs="+", help="provider=model pairs (default: the nine chosen models)")
    rep = sub.add_parser("report", help="print the tables")
    rep.add_argument("--name", required=True)
    sub.add_parser("selftest", help="check the controller and the report with no network")
    args = ap.parse_args()
    if args.cmd == "run":
        if not re.fullmatch(r"[\w.-]+", args.name):
            ap.error("--name may use letters, digits, dot, dash and underscore only")
        return asyncio.run(run_cmd(args))
    if args.cmd == "report":
        return report_cmd(args)
    return selftest_cmd(args)


if __name__ == "__main__":
    raise SystemExit(main())
