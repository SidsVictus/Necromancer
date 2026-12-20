"""Keep the live site in step with the database: export, and publish to surge when something changed.

Every 30 minutes it runs `necromancer export site` (data/repos.js, data/pool.js, feed.xml, sitemap.xml)
and, if those files differ from what was last published, publishes FRONTEND to necromancer.surge.sh.
The first run of each UTC day is `necromancer daily` instead (rescore, picks, export), with only
DAILY_AHEAD days built ahead, so each new day is picked from the verdicts as they are then.
Hosted-judge verdicts stay hidden as always (settings.public_hidden_judges, decision on NVIDIA's trial terms).

Started and restarted by the trial keeper (tools/checks/trial_keeper.py). Log: data/trial/publish.log.
Stop: create data/trial/STOP_PUBLISH.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TRIAL = ROOT / "data" / "trial"
LOG = TRIAL / "publish.log"
STATE = TRIAL / "publish_state.json"
STOP = TRIAL / "STOP_PUBLISH"
NECRO = r"D:\Python Files\Scripts\necromancer.exe"
NPX = r"D:\Launchers\Node JS\npx.cmd"
DOMAIN = "necromancer.surge.sh"
EVERY = 30 * 60
DAILY_AHEAD = 2                     # days picked ahead (settings.feed_schedule_days, overridden here)
WATCHED = ["FRONTEND/data/repos.js", "FRONTEND/data/pool.js", "FRONTEND/feed.xml", "FRONTEND/sitemap.xml"]
NO_WINDOW = subprocess.CREATE_NO_WINDOW


def say(msg: str) -> None:
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")


def digest() -> str:
    h = hashlib.sha256()
    for rel in WATCHED:
        p = ROOT / rel
        h.update(rel.encode())
        h.update(p.read_bytes() if p.exists() else b"")
    return h.hexdigest()


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    except ValueError:
        return {}


def save_state(**changes) -> None:
    STATE.write_text(json.dumps(load_state() | changes), encoding="utf-8")


def run(cmd: list[str], timeout: int, extra_env: dict | None = None) -> tuple[int, str]:
    """Output goes to a file, not a pipe: npx starts node as a grandchild, and a grandchild holding a pipe
    open made the old pipe version hang for hours after a timeout. On timeout the whole tree is killed."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8", **(extra_env or {}))
    out_path = TRIAL / "publish_cmd.out"
    with open(out_path, "w", encoding="utf-8", errors="replace") as out:
        p = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=out, stderr=subprocess.STDOUT,
                             creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
        try:
            code = p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, creationflags=NO_WINDOW)
            p.wait(timeout=60)
            code = -1
    text = out_path.read_text(encoding="utf-8", errors="replace")
    return code, text + ("\n[timed out and killed]" if code == -1 else "")


def once() -> None:
    today = datetime.now(timezone.utc).date().isoformat()
    code = None
    if load_state().get("daily") != today:
        code, out = run([NECRO, "daily"], 3600, {"FEED_SCHEDULE_DAYS": str(DAILY_AHEAD)})
        if code == 0:
            save_state(daily=today)
            say("daily: " + " ".join(l.strip() for l in out.splitlines() if l.startswith(("Scored", "Picks", "  short")))[:300])
        else:
            say(f"daily failed ({code}): {out[-400:]}; exporting instead")
    if code != 0:
        code, out = run([NECRO, "export", "site"], 900)
        if code != 0:
            say(f"export failed ({code}): {out[-400:]}")
            return
    now = digest()
    last = load_state().get("digest")
    if now == last:
        say("no change since the last publish")
        return
    code, out = run([NPX, "-y", "surge", "./FRONTEND", DOMAIN], 900)
    if code != 0 or "Success" not in out:
        say(f"publish failed ({code}): {out[-400:]}")
        return
    save_state(digest=now, published=datetime.now().isoformat(timespec="seconds"))
    note = next((l for l in (ROOT / "FRONTEND/data/repos.js").read_text(encoding="utf-8").splitlines() if l.startswith('"note"')), "")
    say(f"published to {DOMAIN}. {note[:200]}")


def main() -> int:
    say("autopublish started")
    while not STOP.exists():
        try:
            once()
        except Exception as exc:  # noqa: BLE001
            say(f"error: {type(exc).__name__}: {exc}")
        for _ in range(EVERY // 10):
            if STOP.exists():
                break
            time.sleep(10)
    say("STOP_PUBLISH found; autopublish stops")
    return 0


if __name__ == "__main__":
    sys.exit(main())
