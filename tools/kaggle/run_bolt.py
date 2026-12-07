"""Bolt speed test on Kaggle's free GPUs (T4 x2). Runs on Kaggle, not on the laptop.

Pushed by tools/checks/measure_kaggle.py together with a private dataset holding the exact requests
the laptop answered. Downloads the same llama.cpp build (its Linux CUDA 12.8 version) and the same
NVIDIA Bolt file, starts one server per GPU with the laptop's settings, sends the requests in
rounds, and writes the raw answers and timings to /kaggle/working for the laptop to score.

Standard library only. Big files go to /tmp, so the saved output stays small.
"""
from __future__ import annotations

import hashlib
import json
import os
import queue
import subprocess
import tarfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

OUT = Path("/kaggle/working")
TMP = Path("/tmp/bolt")
UA = {"User-Agent": "necromancer-research/0.1"}
GH = "https://github.com/ggml-org/llama.cpp/releases/download/b11459/"
DOWNLOADS = [
    (GH + "llama-b11459-bin-ubuntu-cuda-12.8-x64.tar.gz",
     "cf23d8197ff3e0c422ff7c4e0c1d2ef939cae6bc124daebca91368e5607f52bc"),
    (GH + "cudart-llama-b11459-bin-ubuntu-cuda-12.8-x64.tar.gz",
     "13068bfdd48ce85ef5431d423faf8bf2e426a3fc925d0b9bee0d821b601bd6bf"),
]
MODEL = ("https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB/resolve/main/"
         "Nemotron-3.5-Bolt-E4B-Q4_K_M.gguf",
         "813360d24b7a366bd376f6ad479d4064d33c00568a9ca69eee514832f31f6514")
# Answers at once per GPU. np4 is the laptop's setting (4 slots, 4,096 tokens of context each).
ROUNDS = [("np4", 4), ("np8", 8)]
GPUS = 2
CALL_TIMEOUT = 60          # the laptop test's limit too


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 22), b""):
            h.update(block)
    return h.hexdigest()


def fetch(url: str, want: str) -> Path:
    dest = TMP / url.rsplit("/", 1)[1]
    if dest.exists() and sha256(dest) == want:
        return dest
    started = time.monotonic()
    for attempt in range(5):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=120) as resp, dest.open("wb") as fh:
                while block := resp.read(1 << 22):
                    fh.write(block)
            break
        except Exception as exc:  # noqa: BLE001
            log(f"{dest.name}: {type(exc).__name__}, trying again")
            time.sleep(10 * (attempt + 1))
    else:
        raise RuntimeError(f"could not download {dest.name}")
    got = sha256(dest)
    if got != want:
        raise RuntimeError(f"{dest.name}: checksum mismatch ({got})")
    log(f"got {dest.name}, {dest.stat().st_size / 1e9:.2f} GB in {time.monotonic() - started:.0f} s, checksum good")
    return dest


def unpack(archives: list[Path]) -> tuple[Path, str]:
    root = TMP / "llama"
    root.mkdir(parents=True, exist_ok=True)
    for path in archives:
        with tarfile.open(path) as tar:
            try:
                tar.extractall(root, filter="data")
            except TypeError:            # Python without extraction filters
                tar.extractall(root)
    exe = next(root.rglob("llama-server"))
    exe.chmod(0o755)
    libdirs = sorted({str(f.parent) for f in root.rglob("*.so*")})
    return exe, ":".join(libdirs + [os.environ.get("LD_LIBRARY_PATH", "")])


def smi(query: str) -> list[list[str]]:
    try:
        out = subprocess.run(["nvidia-smi", f"--query-gpu={query}", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=20).stdout
        return [[c.strip() for c in line.split(",")] for line in out.strip().splitlines()]
    except Exception:  # noqa: BLE001
        return []


class GpuWatch(threading.Thread):
    """Every 2 s: memory, temperature, clock and power per GPU, keeping the peaks."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.halt = threading.Event()
        self.peak_mib: dict[str, int] = {}
        self.samples: list[list[str]] = []

    def run(self) -> None:
        while not self.halt.is_set():
            for row in smi("index,memory.used,temperature.gpu,clocks.sm,power.draw"):
                try:
                    self.peak_mib[row[0]] = max(self.peak_mib.get(row[0], 0), int(float(row[1])))
                except (ValueError, IndexError):
                    pass
                self.samples.append([time.strftime("%H:%M:%S"), *row])
            self.halt.wait(2)


def start_servers(exe: Path, libpath: str, model: Path, slots: int, name: str) -> list[subprocess.Popen]:
    procs = []
    for gpu in range(GPUS):
        env = dict(os.environ, CUDA_VISIBLE_DEVICES=str(gpu), LD_LIBRARY_PATH=libpath)
        logf = (OUT / f"server_{name}_gpu{gpu}.log").open("w")
        cmd = [str(exe), "-m", str(model), "--alias", "nemotron-bolt", "--host", "127.0.0.1",
               "--port", str(8080 + gpu), "-c", str(4096 * slots), "-np", str(slots), "-ngl", "999",
               "--jinja", "--reasoning", "off", "--metrics"]
        procs.append(subprocess.Popen(cmd, env=env, stdout=logf, stderr=subprocess.STDOUT))
    deadline = time.time() + 900
    for gpu, proc in enumerate(procs):
        while True:
            if proc.poll() is not None:
                raise RuntimeError(f"server on GPU {gpu} stopped with code {proc.returncode}; "
                                   f"see server_{name}_gpu{gpu}.log")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{8080 + gpu}/health", timeout=5) as resp:
                    if b"ok" in resp.read():
                        break
            except Exception:  # noqa: BLE001  (503 while the model loads)
                pass
            if time.time() > deadline:
                raise RuntimeError(f"server on GPU {gpu} not ready after 15 minutes")
            time.sleep(3)
    return procs


def post(port: int, payload: dict) -> dict:
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions",
                                 data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    t = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=CALL_TIMEOUT) as resp:
            return {"http": resp.status, "body": resp.read().decode("utf-8", "replace"),
                    "seconds": round(time.monotonic() - t, 2)}
    except urllib.error.HTTPError as exc:
        return {"http": exc.code, "body": exc.read().decode("utf-8", "replace")[:4000],
                "seconds": round(time.monotonic() - t, 2)}
    except Exception as exc:  # noqa: BLE001
        timed_out = isinstance(exc, TimeoutError) or "timed out" in str(exc)
        return {"http": None, "error": "timeout" if timed_out else "neterr",
                "detail": f"{type(exc).__name__}: {exc}"[:200], "seconds": round(time.monotonic() - t, 2)}


def run_round(name: str, slots: int, requests: list[dict], exe: Path, libpath: str, model: Path) -> dict:
    t_load = time.monotonic()
    procs = start_servers(exe, libpath, model, slots, name)
    load_seconds = round(time.monotonic() - t_load, 1)
    rows: list[dict] = []
    lock = threading.Lock()
    watch = GpuWatch()
    try:
        for r in (r for r in requests if r["warmup"]):         # warm-up, not counted
            for gpu in range(GPUS):
                post(8080 + gpu, r["payload"])
        work: queue.Queue = queue.Queue()
        for r in requests:
            if not r["warmup"]:
                work.put(r)

        def worker(port: int) -> None:
            while True:
                try:
                    r = work.get_nowait()
                except queue.Empty:
                    return
                res = post(port, r["payload"])
                res.update(repo=r["repo"], gpu=port - 8080)
                with lock:
                    rows.append(res)
                    if len(rows) % 50 == 0:
                        log(f"  {name}: {len(rows)} answered")

        watch.start()
        started = time.monotonic()
        threads = [threading.Thread(target=worker, args=(8080 + i % GPUS,)) for i in range(slots * GPUS)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        wall = time.monotonic() - started
    finally:
        watch.halt.set()
        for proc in procs:
            proc.terminate()
        for proc in procs:
            try:
                proc.wait(timeout=60)
            except subprocess.TimeoutExpired:
                proc.kill()
    with (OUT / f"round_{name}.jsonl").open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")
    return {"name": name, "slots_per_gpu": slots, "concurrency": slots * GPUS, "asked": len(rows),
            "wall_seconds": round(wall, 1), "load_seconds": load_seconds,
            "peak_gpu_mib": watch.peak_mib, "gpu_samples": watch.samples}


def main() -> None:
    TMP.mkdir(parents=True, exist_ok=True)
    meta: dict = {"started": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()), "rounds": [],
                  "gpus": smi("index,name,memory.total,driver_version")}
    log(f"GPUs: {meta['gpus']}")
    try:
        # Without a verified phone number Kaggle runs the session on CPU with no internet,
        # silently, whatever the settings ask for. Say so instead of retrying downloads.
        if not meta["gpus"]:
            raise RuntimeError("no GPU in this session (is the Kaggle account phone-verified?)")
        try:
            urllib.request.urlopen(urllib.request.Request("https://huggingface.co", headers=UA), timeout=20).close()
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"no internet in this session ({type(exc).__name__}); "
                               "is the Kaggle account phone-verified?") from exc
        req_path = next(Path("/kaggle/input").rglob("requests.jsonl"))
        requests = [json.loads(line) for line in req_path.open(encoding="utf-8")]
        log(f"{len(requests)} requests from {req_path}")
        exe, libpath = unpack([fetch(url, sha) for url, sha in DOWNLOADS])
        model = fetch(*MODEL)
        for name, slots in ROUNDS:
            log(f"round {name}: {slots} at once per GPU, {slots * GPUS} in all")
            rnd = run_round(name, slots, requests, exe, libpath, model)
            meta["rounds"].append(rnd)
            log(f"round {name}: {rnd['asked']} answers in {rnd['wall_seconds']} s, peak MiB {rnd['peak_gpu_mib']}")
    except Exception as exc:  # noqa: BLE001  (keep the output so the laptop can read what went wrong)
        meta["error"] = f"{type(exc).__name__}: {exc}"
        log(f"FAILED: {meta['error']}")
    meta["finished"] = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
    (OUT / "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
