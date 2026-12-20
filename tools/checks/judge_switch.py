"""Trial: choose who judges new repos, hosted Bolt (NVIDIA) or local Bolt (this laptop's GPU).

The owner's rule (10 Dec 2026): NVIDIA judges while it manages at least FLOOR repos an hour; below that the
laptop's GPU takes over and NVIDIA is left alone so its rate limits can recover. The GPU runs only then.

    hosted mode  NVIDIA's loop runs, the local server and loop are stopped. After NVIDIA has had an hour, if it
                 judged fewer than FLOOR repos in the last hour (and there was enough work waiting), switch.
    local mode   the local server and loop run, NVIDIA's loop is stopped. NVIDIA rests REST_FIRST hours, then
                 gets a PROBE_MIN minute test on random repos (local keeps going on the oldest ones, so they
                 seldom meet). At FLOOR an hour or better it takes over again and the GPU stops; otherwise its
                 rest doubles, up to REST_MAX hours.

Speeds are read from the database: model verdicts saved per hour (rule-decided repos are not counted, so the
test is a little strict). It drives the keeper's jobs through their stop files and stops the running
processes itself. State: data/trial/judge_switch.json. Log: data/trial/judge_switch.log.
Stop: data/trial/STOP_SWITCH (the jobs then stay as they are). Run by the keeper.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[2]
TRIAL = ROOT / "data" / "trial"
DB = ROOT / "data" / "necromancer.db"
STATE = TRIAL / "judge_switch.json"
LOG = TRIAL / "judge_switch.log"
PROBE_LOG = TRIAL / "judge_probe.log"
STOP = TRIAL / "STOP_SWITCH"
STOP_HOSTED = TRIAL / "intake" / "STOP_JUDGING"
STOP_SERVER = TRIAL / "STOP_LOCAL_BOLT"
STOP_LOCAL = TRIAL / "intake" / "STOP_LOCAL_JUDGING"
EXE = r"D:\Python Files\Scripts\necromancer.exe"

FLOOR = 1700         # repos an hour
CHECK = 300          # seconds between looks
REST_FIRST, REST_MAX = 2.0, 12.0   # hours NVIDIA rests after a switch to local; doubles after each failed test
PROBE_MIN = 20       # minutes
MIN_WORK = 1000      # repos waiting below which a slow NVIDIA is not its own fault, so nothing switches


def now() -> datetime:
    return datetime.now(timezone.utc)


def say(msg: str) -> None:
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")


def load() -> dict:
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    # First run: local Bolt took over by hand on 10 Dec 2026 at 22:27 (India time) after NVIDIA's rate limits.
    since = datetime(2026, 12, 10, 16, 57, tzinfo=timezone.utc)
    return {"mode": "local", "since": since.isoformat(), "rest_hours": REST_FIRST,
            "rest_until": (since + timedelta(hours=REST_FIRST)).isoformat(), "probe": None, "last_test": None}


def save(st: dict) -> None:
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1), encoding="utf-8")
    tmp.replace(STATE)


def sql_time(d: datetime) -> str:
    return d.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def judged(prefix: str, start: datetime, end: datetime | None = None) -> int:
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=30)
    try:
        return con.execute("select count(*) from repos where status != 'UNKNOWN' and classified_by like ? and "
                           "last_attempt_at >= ? and last_attempt_at < ?",
                           (prefix + "%", sql_time(start), sql_time(end or now()))).fetchone()[0]
    finally:
        con.close()


def waiting() -> int:
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=30)
    try:
        return con.execute("select count(*) from repos where status = 'UNKNOWN' and "
                           "coalesce(classify_attempts, 0) = 0").fetchone()[0]
    finally:
        con.close()


def kill_matching(*parts: str) -> int:
    """Stop every process whose command line holds all parts, with its children."""
    me, n = os.getpid(), 0
    for p in psutil.process_iter(["pid", "cmdline"]):
        try:
            line = " ".join(p.info["cmdline"] or [])
            if p.pid == me or not all(x in line for x in parts):
                continue
            for c in p.children(recursive=True):
                c.kill()
            p.kill()
            n += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return n


def alive(pid: int | None) -> bool:
    try:
        return bool(pid) and psutil.Process(pid).is_running() and psutil.Process(pid).status() != "zombie"
    except psutil.NoSuchProcess:
        return False


def go_local(st: dict, why: str) -> None:
    STOP_HOSTED.touch()
    kill_matching("judge_new_loop.ps1")
    kill_matching("classify", "--providers nim", "nemotron")
    STOP_SERVER.unlink(missing_ok=True)
    STOP_LOCAL.unlink(missing_ok=True)
    t = now()
    st.update(mode="local", since=t.isoformat(), rest_until=(t + timedelta(hours=st["rest_hours"])).isoformat(),
              probe=None)
    say(f"to LOCAL: {why}. NVIDIA rests {st['rest_hours']:g} hours, tested again at "
        f"{(t + timedelta(hours=st['rest_hours'])).astimezone():%d %b %H:%M}")


def go_hosted(st: dict, why: str) -> None:
    STOP_LOCAL.touch()
    STOP_SERVER.touch()
    kill_matching("judge_local_loop.ps1")
    kill_matching("classify", "--providers local")
    kill_matching("llama-server", "nemotron-bolt")
    STOP_HOSTED.unlink(missing_ok=True)
    st.update(mode="hosted", since=now().isoformat(), rest_hours=REST_FIRST, rest_until=None, probe=None)
    say(f"to HOSTED: {why}. The GPU is stopped")


def start_probe(st: dict) -> None:
    env = dict(os.environ, PYTHONIOENCODING="utf-8", ARCHIVIST_NIM_RPM="120")
    with open(PROBE_LOG, "a", encoding="utf-8") as out:
        out.write(f"\n=== test at {datetime.now():%Y-%m-%d %H:%M:%S}\n")
        out.flush()
        p = subprocess.Popen([EXE, "classify", "--providers", "nim", "--model", "nvidia/nemotron-3.5-bolt-e4b",
                              "--concurrency", "6", "--order", "random", "--limit", "1500"],
                             cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                             creationflags=subprocess.CREATE_NO_WINDOW)
    st["probe"] = {"pid": p.pid, "start": now().isoformat()}
    say(f"testing NVIDIA for {PROBE_MIN} minutes on random repos (pid {p.pid})")


def finish_probe(st: dict) -> None:
    pr = st["probe"]
    start = datetime.fromisoformat(pr["start"])
    if alive(pr["pid"]):
        for c in psutil.Process(pr["pid"]).children(recursive=True):
            c.kill()
        psutil.Process(pr["pid"]).kill()
    end = min(now(), start + timedelta(minutes=PROBE_MIN))
    got = judged("nim:", start, end)
    rate = got * 60 / PROBE_MIN   # a test that stopped early (parked by rate limits) still counts the full time
    st["probe"] = None
    st["last_test"] = {"utc": now().isoformat(), "rate": round(rate)}
    if rate >= FLOOR:
        go_hosted(st, f"NVIDIA's test judged {got} repos in {PROBE_MIN} minutes, {rate:,.0f} an hour")
    else:
        st["rest_hours"] = min(st["rest_hours"] * 2, REST_MAX)
        st["rest_until"] = (now() + timedelta(hours=st["rest_hours"])).isoformat()
        say(f"NVIDIA's test: {got} repos in {PROBE_MIN} minutes, {rate:,.0f} an hour, under {FLOOR:,}. Local stays; "
            f"NVIDIA rests {st['rest_hours']:g} hours, tested again at "
            f"{datetime.fromisoformat(st['rest_until']).astimezone():%d %b %H:%M}")


def tick(st: dict) -> None:
    t = now()
    if st["mode"] == "hosted":
        if t - datetime.fromisoformat(st["since"]) < timedelta(hours=1):
            return
        got = judged("nim:", t - timedelta(hours=1))
        if got < FLOOR and waiting() >= MIN_WORK:
            go_local(st, f"NVIDIA judged {got:,} repos in the last hour, under {FLOOR:,}")
        return
    if st.get("probe"):
        pr = st["probe"]
        if not alive(pr["pid"]) or t - datetime.fromisoformat(pr["start"]) >= timedelta(minutes=PROBE_MIN):
            finish_probe(st)
        return
    if st.get("rest_until") and t >= datetime.fromisoformat(st["rest_until"]):
        if waiting() >= MIN_WORK:
            start_probe(st)
        else:
            st["rest_until"] = (t + timedelta(hours=1)).isoformat()
            say("NVIDIA's test put off an hour: too few repos waiting to measure it")


def main() -> int:
    st = load()
    say(f"switch started (pid {os.getpid()}), mode {st['mode']}")
    while not STOP.exists():
        try:
            tick(st)
            save(st)
        except Exception as exc:  # noqa: BLE001
            say(f"error: {type(exc).__name__}: {exc}")
        time.sleep(CHECK)
    say("STOP_SWITCH found; stopping, the jobs stay as they are")
    return 0


if __name__ == "__main__":
    sys.exit(main())
