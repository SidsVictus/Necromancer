"""Download what it takes to run Nemotron 3.5 Bolt E4B on this machine, for free.

    python tools/local/get_bolt.py                       # into D:\\Launchers\\OPENCODE\\local-llm
    python tools/local/get_bolt.py --root E:\\llm --cuda 12.4

Fetches three files, each pinned to a version and checked against its SHA-256:
  - llama.cpp's ready-made Windows server, build b11459 (the build NVIDIA's model card uses)
  - the CUDA runtime files that go next to it
  - NVIDIA's 4-bit model file, Nemotron-3.5-Bolt-E4B-Q4_K_M.gguf (6.18 GB, licence OpenMDW-1.1)

Interrupted downloads resume. Nothing is installed system-wide: everything lands in --root,
outside the project, so git and the backups of data/ never see it. Then start the server with
tools/local/start_bolt.cmd.
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

UA = {"User-Agent": "necromancer-research/0.1"}
BUILD = "b11459"
GH = f"https://github.com/ggml-org/llama.cpp/releases/download/{BUILD}/"
MODEL_URL = ("https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB/resolve/main/"
             "Nemotron-3.5-Bolt-E4B-Q4_K_M.gguf")
MODEL_SHA = "813360d24b7a366bd376f6ad479d4064d33c00568a9ca69eee514832f31f6514"
# NVIDIA's DFlash drafter is not fetched: measured 2026-12-06 it made Bolt 35% slower on the RTX 3050
# (only 25% of guessed tokens kept), so the owner had it deleted. See the plan's local Bolt results.
RUNTIME = {
    "13.4": [(f"llama-{BUILD}-bin-win-cuda-13.4-x64.zip",
              "d44ef0696ba0e88c5d08d84e308282b46ee0ba59b882aca22da9afbd63933088"),
             ("cudart-llama-bin-win-cuda-13.4-x64.zip",
              "738f8c251ac22b70c3ae6f83a10cf222725df0395246a2cf58f32bdb85fbe668")],
    "12.4": [(f"llama-{BUILD}-bin-win-cuda-12.4-x64.zip",
              "ffa28270ee78e5e4f2113dee51c3aead3ead400987b67b11c76887469c82f588"),
             ("cudart-llama-bin-win-cuda-12.4-x64.zip",
              "8c79a9b226de4b3cacfd1f83d24f962d0773be79f1e7b75c6af4ded7e32ae1d6")],
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def fetch(url: str, dest: Path, want_sha: str) -> None:
    if dest.exists() and sha256(dest) == want_sha:
        print(f"have {dest.name}, checksum good")
        return
    part = dest.with_name(dest.name + ".part")
    for attempt in range(8):
        have = part.stat().st_size if part.exists() else 0
        req = urllib.request.Request(url, headers={**UA, **({"Range": f"bytes={have}-"} if have else {})})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                if have and resp.status != 206:   # the server ignored the range: start again
                    have = 0
                    part.unlink(missing_ok=True)
                total = have + int(resp.headers.get("Content-Length") or 0)
                started, last, start_have = time.monotonic(), 0.0, have
                with part.open("ab") as fh:
                    while True:
                        block = resp.read(1 << 20)
                        if not block:
                            break
                        fh.write(block)
                        have += len(block)
                        now = time.monotonic()
                        if now - last > 15:
                            rate = (have - start_have) / max(now - started, 1e-6)
                            print(f"  {dest.name}: {have / 1e9:.2f} of {total / 1e9:.2f} GB, {rate / 1e6:.1f} MB/s", flush=True)
                            last = now
            break
        except Exception as exc:  # noqa: BLE001
            print(f"  {dest.name}: {type(exc).__name__}, resuming (try {attempt + 1})", flush=True)
            time.sleep(5 * (attempt + 1))
    else:
        sys.exit(f"could not download {dest.name}")
    got = sha256(part)
    if got != want_sha:
        part.unlink()
        sys.exit(f"{dest.name}: checksum mismatch (got {got}); deleted, run again")
    part.replace(dest)
    print(f"got {dest.name}, checksum good")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=r"D:\Launchers\OPENCODE\local-llm")
    ap.add_argument("--cuda", choices=sorted(RUNTIME), default="13.4",
                    help="13.4 needs a recent driver; 12.4 works with older ones")
    ap.add_argument("--skip-model", action="store_true")
    args = ap.parse_args()

    root = Path(args.root)
    downloads, server, models = root / "downloads", root / f"llama.cpp-{BUILD}-cuda{args.cuda}", root / "models"
    for d in (downloads, server, models):
        d.mkdir(parents=True, exist_ok=True)

    for name, sha in RUNTIME[args.cuda]:
        zpath = downloads / name
        fetch(GH + name, zpath, sha)
        marker = server / f".unpacked-{sha[:16]}"
        if not marker.exists():   # unpack once; a running server locks its files
            with zipfile.ZipFile(zpath) as z:
                z.extractall(server)   # zipfile drops absolute paths and ".." parts
            marker.touch()
    exe = next(server.rglob("llama-server.exe"), None)
    print(f"server: {exe or 'llama-server.exe NOT FOUND in ' + str(server)}")

    if not args.skip_model:
        fetch(MODEL_URL, models / "Nemotron-3.5-Bolt-E4B-Q4_K_M.gguf", MODEL_SHA)
    print(r"done. Start it with: tools\local\start_bolt.cmd")
    return 0


if __name__ == "__main__":
    sys.exit(main())
