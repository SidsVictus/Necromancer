"""Keep the live site in step with the database: export, and publish to surge when something changed.

Every 30 minutes it runs `necromancer export site` (data/repos.js, data/pool.js, feed.xml, sitemap.xml)
and, if those files differ from what was last published, publishes FRONTEND to necromancer.surge.sh.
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
from datetime import datetime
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


def run(cmd: list[str], timeout: int) -> tuple[int, str]:
    """Output goes to a file, not a pipe: npx starts node as a grandchild, and a grandchild holding a pipe
    open made the old pipe version hang for hours after a timeout. On timeout the whole tree is killed."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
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
    code, out = run([NECRO, "export", "site"], 900)
    if code != 0:
        say(f"export failed ({code}): {out[-400:]}")
        return
    now = digest()
    last = json.loads(STATE.read_text(encoding="utf-8")).get("digest") if STATE.exists() else None
    if now == last:
        say("no change since the last publish")
        return
    code, out = run([NPX, "-y", "surge", "./FRONTEND", DOMAIN], 900)
    if code != 0 or "Success" not in out:
        say(f"publish failed ({code}): {out[-400:]}")
        return
    STATE.write_text(json.dumps({"digest": now, "published": datetime.now().isoformat(timespec="seconds")}), encoding="utf-8")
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
