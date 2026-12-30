"""Trial: keep the intake, the Bolt judge loop, the classifier rounds and their two reports running.

Every minute it looks for each job and starts it again if it has ended (its hours ran out, it crashed,
or the laptop was restarted). It never touches a job that is running, and it never starts a job while
that job's stop file exists, so the stop files still work:

    data/trial/intake/STOP              intake
    data/trial/intake/STOP_JUDGING      hosted Bolt judge loop (NVIDIA)
    data/trial/STOP_LOCAL_BOLT          the local Bolt server on this laptop's GPU
    data/trial/intake/STOP_LOCAL_JUDGING  local Bolt judge loop
    data/trial/classifier/STOP_ROUNDS   classifier rounds
    data/trial/classifier/STOP_ROUNDS_DOC  the Trial Rounds doc watcher
    data/trial/STOP_PUBLISH             the site autopublish (export and publish every 30 minutes)
    data/trial/STOP_SWITCH              the judge switch (tools/checks/judge_switch.py), which picks NVIDIA or
                                        local Bolt by speed and sets the three judging stop files above itself
    data/trial/STOP_STATUS_PAGE         the status page
    data/trial/card_writer_cloud/STOP   the card writer on Google's servers (tools/checks/card_writer_cloud.py)
    data/trial/gemini_judge/STOP_GEMINI the Gemini recheck of Bolt's verdicts (data/trial/gemini_judge/recheck_bolt.cmd)
                                        and Gemini Decision 1 on never-judged repos
    data/trial/classifier/STOP_SETTLE   the classifier settling clear cases among never-judged repos
    data/trial/card_writer_kaggle/STOP_WATCH  the Kaggle card writer (pulls each batch, pushes the next);
                                        it also writes this file itself if a batch fails twice
    data/trial/STOP_STILL_THERE         the "still there?" check that takes deleted or private repos off the site
    data/trial/STOP_KEEPER              this keeper itself (it then starts nothing)

Started at logon by a shortcut in the Windows Startup folder ("Necromancer trial keeper"); delete the
shortcut to stop that. Restarts are written to data/trial/keeper.log. Testing only, like the rest of the trial.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[2]
TRIAL = ROOT / "data" / "trial"
LOG = TRIAL / "keeper.log"
OUT = TRIAL / "keeper"
PY = r"D:\Python Files\python.exe"
LLM = Path(r"D:\Launchers\OPENCODE\local-llm")
# Same settings as tools/local/start_bolt.cmd: 4 slots sharing 16,384 tokens, all layers on the GPU, no reasoning.
BOLT_SERVER = [str(LLM / "llama.cpp-b11459-cuda13.4" / "llama-server.exe"),
               "-m", str(LLM / "models" / "Nemotron-3.5-Bolt-E4B-Q4_K_M.gguf"), "--alias", "nemotron-bolt",
               "--host", "127.0.0.1", "--port", "8080", "-c", "16384", "-np", "4", "-ngl", "999",
               "--jinja", "--reasoning", "off", "--metrics"]
CHECK_EVERY = 60          # seconds
BACKOFF = 300             # a job that ended this soon after being started waits this long before the next try
                          # (a job's own "backoff" overrides it: the judges come back after 60 s, so new repos never wait long)

JOBS = [
    {"name": "intake", "match": ("trial_intake.py", " run"), "stop": TRIAL / "intake" / "STOP",
     "cmd": [PY, "tools/checks/trial_intake.py", "run", "--hours", "24", "--census", "10000", "--sampler-step", "3"]},
    {"name": "judge", "match": ("judge_new_loop.ps1",), "stop": TRIAL / "intake" / "STOP_JUDGING",
     "cmd": ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(TRIAL / "judge_new_loop.ps1")]},
    {"name": "bolt-server", "match": ("llama-server", "nemotron-bolt"), "stop": TRIAL / "STOP_LOCAL_BOLT",
     "cmd": BOLT_SERVER},
    {"name": "judge-local", "match": ("judge_local_loop.ps1",), "stop": TRIAL / "intake" / "STOP_LOCAL_JUDGING",
     "cmd": ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(TRIAL / "judge_local_loop.ps1")]},
    {"name": "judge-switch", "match": ("judge_switch.py",), "stop": TRIAL / "STOP_SWITCH",
     "cmd": [PY, "tools/checks/judge_switch.py"]},
    {"name": "rounds", "match": ("trial_rounds.py", " run"), "stop": TRIAL / "classifier" / "STOP_ROUNDS",
     "cmd": [PY, "tools/checks/trial_rounds.py", "run", "--hours", "24", "--gap", "50"]},
    {"name": "rounds-doc", "match": ("trial_rounds_doc.py", "watch"), "stop": TRIAL / "classifier" / "STOP_ROUNDS_DOC",
     "cmd": [PY, "tools/checks/trial_rounds_doc.py", "watch", "--hours", "24"]},
    {"name": "status-page", "match": ("trial_status_page.py", "--watch"), "stop": TRIAL / "STOP_STATUS_PAGE",
     "cmd": [PY, "tools/checks/trial_status_page.py", "--watch", "30", "--hours", "24"]},
    # Not a trial job: keeps the live site in step with the database (export, publish when changed, every 30 min).
    {"name": "site-publish", "match": ("site_autopublish.py",), "stop": TRIAL / "STOP_PUBLISH",
     "cmd": [PY, "tools/checks/site_autopublish.py"]},
    # Card sentences for the site, written by Gemini Flash-Lite on Google's free tier (no GPU here). When nothing
    # is left it exits, and the next start picks up repos that joined the site since.
    {"name": "cloud-writer", "match": ("card_writer_cloud.py", " run"), "stop": TRIAL / "card_writer_cloud" / "STOP",
     "cmd": [PY, "tools/checks/card_writer_cloud.py", "run"]},
    # Gemini Decision 2 rejudges every Bolt verdict, queue by queue. Each queue only holds repos Bolt still owns,
    # and the daily count lives in quota.json, so a restart picks up where it stopped without going over the cap.
    {"name": "gemini-recheck", "match": ("recheck_bolt.cmd",), "stop": TRIAL / "gemini_judge" / "STOP_GEMINI",
     "cmd": ["cmd.exe", "/c", str(TRIAL / "gemini_judge" / "recheck_bolt.cmd")], "backoff": 60},
    # Gemini Decision 1 (its own free 10,000 a day) judges never-judged repos with even ids; Decision 2 takes
    # the odd ids once its recheck is done (last step of recheck_bolt.cmd). Same stop file as the recheck.
    {"name": "gemini-d1", "match": ("gemini_judge.py", "gemini-decision-1"), "stop": TRIAL / "gemini_judge" / "STOP_GEMINI",
     "cmd": [PY, "tools/checks/gemini_judge.py", "run", "--queue", "unread", "--model", "gemini-decision-1",
             "--half", "even"], "backoff": 60},
    # The classifier (trained on Gemini) settles never-judged repos it is at least 90% sure about, plus the free
    # checks; Gemini reads only the rest. Approved for the site by the owner on 21 Dec.
    {"name": "classifier-settle", "match": ("classifier_settle.py", " run"), "stop": TRIAL / "classifier" / "STOP_SETTLE",
     "cmd": [PY, "tools/checks/classifier_settle.py", "run"]},
    {"name": "kaggle-writer", "match": ("card_writer_kaggle.py", " watch"),
     "stop": TRIAL / "card_writer_kaggle" / "STOP_WATCH",
     "cmd": [PY, "tools/checks/card_writer_kaggle.py", "watch"]},
    {"name": "still-there", "match": ("still_there.py", " run"),
     "stop": TRIAL / "STOP_STILL_THERE",
     "cmd": [PY, "tools/checks/still_there.py", "run"]},
]


def say(msg: str) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")


def command_lines() -> list[tuple[int, str, str]]:
    """(pid, program name, command line) of every process we may look at."""
    out = []
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            out.append((p.info["pid"], (p.info["name"] or "").lower(), " ".join(p.info["cmdline"] or [])))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return out


def running(job: dict, lines: list[tuple[int, str, str]]) -> bool:
    return any(all(m in line for m in job["match"]) for _, _, line in lines)


def start(job: dict) -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    with open(OUT / f"{job['name']}.out", "a", encoding="utf-8") as out:
        out.write(f"\n=== started by the keeper at {datetime.now():%Y-%m-%d %H:%M:%S}\n")
        out.flush()
        try:  # leave any job object the keeper sits in, so a job outlives the keeper
            p = subprocess.Popen(job["cmd"], cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=out,
                                 stderr=subprocess.STDOUT, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB)
        except OSError:
            p = subprocess.Popen(job["cmd"], cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=out,
                                 stderr=subprocess.STDOUT, creationflags=flags)
    return p.pid


def another_keeper(lines: list[tuple[int, str, str]]) -> bool:
    """Only a Python process running this file counts; a shell that launched one does not."""
    me = os.getpid()
    return any(name in ("python.exe", "pythonw.exe") and "trial_keeper.py" in line and pid != me
               for pid, name, line in lines)


def main() -> int:
    lines = command_lines()
    if another_keeper(lines):
        return 0
    say(f"keeper started (pid {os.getpid()})")
    last_start: dict[str, float] = {}
    skipped: set[str] = set()
    while True:
        if (TRIAL / "STOP_KEEPER").exists():
            say("STOP_KEEPER found; the keeper stops and starts nothing")
            return 0
        lines = command_lines()
        for job in JOBS:
            if running(job, lines):
                skipped.discard(job["name"])
                continue
            if job["stop"] is not None and job["stop"].exists():
                if job["name"] not in skipped:
                    say(f"{job['name']}: not running and its stop file is there, so it stays stopped")
                    skipped.add(job["name"])
                continue
            if time.time() - last_start.get(job["name"], 0) < job.get("backoff", BACKOFF):
                continue
            try:
                pid = start(job)
                last_start[job["name"]] = time.time()
                say(f"{job['name']}: was not running; started again (pid {pid})")
            except Exception as exc:  # noqa: BLE001
                say(f"{job['name']}: could not start: {type(exc).__name__}: {exc}")
        time.sleep(CHECK_EVERY)


if __name__ == "__main__":
    sys.exit(main())
