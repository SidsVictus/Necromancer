"""Gemma card writer on Kaggle's free GPUs (T4 x2). Runs on Kaggle, not on the laptop.

Pushed by tools/checks/card_writer_kaggle.py together with a private dataset that holds the batch of
site repos (rows.jsonl.gz) and the writer's own code (trial_writer_v3.py, trial_writer_test.py), so the
sentences come from exactly the pipeline the laptop runs: Gemma 4 E4B Q4_0, variant D2.

Downloads the same llama.cpp build as the laptop (b11459, its Linux CUDA 12.8 version, proven on Kaggle
by run_bolt.py on 6 Dec) and the same Gemma file (ggml-org, byte for byte the laptop's), starts one
server per GPU with several slots, and runs one repo per slot until the batch is done or the hours in
batch.json are used. Every finished repo is appended to /kaggle/working/written.jsonl at once, so a run
that is cut short still leaves its work behind. The laptop then saves them with `pull`.

Standard library only. Big files go to /tmp, so the saved output stays small.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import queue
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
from pathlib import Path

OUT = Path("/kaggle/working")
TMP = Path("/tmp/writer")
UA = {"User-Agent": "necromancer-research/0.1"}
GH = "https://github.com/ggml-org/llama.cpp/releases/download/b11459/"
DOWNLOADS = [
    (GH + "llama-b11459-bin-ubuntu-cuda-12.8-x64.tar.gz",
     "cf23d8197ff3e0c422ff7c4e0c1d2ef939cae6bc124daebca91368e5607f52bc"),
    (GH + "cudart-llama-b11459-bin-ubuntu-cuda-12.8-x64.tar.gz",
     "13068bfdd48ce85ef5431d423faf8bf2e426a3fc925d0b9bee0d821b601bd6bf"),
]
MODEL = ("https://huggingface.co/ggml-org/gemma-4-E4B-it-GGUF/resolve/main/gemma-4-E4B-it-Q4_0.gguf",
         "a555b900214b477d8880e7832e0b8925e139b0159640036b09fe472b6f2097f2")
ALIAS = "e4b_q4"
VARIANT = "D2"
SLOTS = 4                  # repos at once per GPU; each slot gets the laptop's 8,192 tokens of context
CTX_PER_SLOT = 8192
BASE_PORT = 8091


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 22), b""):
            h.update(block)
    return h.hexdigest()


def fetch(url: str, want: str) -> Path:
    TMP.mkdir(parents=True, exist_ok=True)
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
            got = sha256(dest)
            if got == want:
                break
            # A stream can end early with no error; a bad file gets downloaded again.
            log(f"{dest.name}: checksum mismatch ({dest.stat().st_size} bytes), trying again")
        except Exception as exc:  # noqa: BLE001
            log(f"{dest.name}: {type(exc).__name__}, trying again")
        dest.unlink(missing_ok=True)
        time.sleep(10 * (attempt + 1))
    else:
        raise RuntimeError(f"could not download {dest.name} with a good checksum")
    log(f"got {dest.name}, {dest.stat().st_size / 1e9:.2f} GB in {time.monotonic() - started:.0f} s, checksum good")
    return dest


def unpack(archives: list[Path]) -> tuple[Path, str]:
    root = TMP / "llama"
    root.mkdir(parents=True, exist_ok=True)
    for path in archives:
        with tarfile.open(path) as tar:
            try:
                tar.extractall(root, filter="data")
            except TypeError:
                tar.extractall(root)
    exe = next(root.rglob("llama-server"))
    exe.chmod(0o755)
    libdirs = sorted({str(f.parent) for f in root.rglob("*.so*")})
    return exe, ":".join(libdirs + [os.environ.get("LD_LIBRARY_PATH", "")])


def gpus() -> list[str]:
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=index,name,memory.total", "--format=csv,noheader"],
                             capture_output=True, text=True, timeout=20).stdout
        return [line.strip() for line in out.strip().splitlines() if line.strip()]
    except Exception:  # noqa: BLE001
        return []


def start_servers(exe: Path, libpath: str, model: Path, n_gpu: int) -> list[subprocess.Popen]:
    procs = []
    for g in range(n_gpu):
        env = dict(os.environ, CUDA_VISIBLE_DEVICES=str(g), LD_LIBRARY_PATH=libpath)
        logf = (OUT / f"server_gpu{g}.log").open("w")
        # The laptop's settings (card_writer.py via trial_writer_v3.start_server), with SLOTS slots.
        cmd = [str(exe), "-m", str(model), "--alias", ALIAS, "--host", "127.0.0.1", "--port", str(BASE_PORT + g),
               "-c", str(CTX_PER_SLOT * SLOTS), "-np", str(SLOTS), "--jinja", "--reasoning", "off",
               "--reasoning-budget", "0", "--no-warmup", "--fit", "off", "-ngl", "999"]
        procs.append(subprocess.Popen(cmd, env=env, stdout=logf, stderr=subprocess.STDOUT))
    deadline = time.time() + 900
    for g, proc in enumerate(procs):
        while True:
            if proc.poll() is not None:
                raise RuntimeError(f"server on GPU {g} stopped with code {proc.returncode}; see server_gpu{g}.log")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{BASE_PORT + g}/health", timeout=5) as resp:
                    if b"ok" in resp.read():
                        break
            except Exception:  # noqa: BLE001
                pass
            if time.time() > deadline:
                raise RuntimeError(f"server on GPU {g} not ready after 15 minutes")
            time.sleep(3)
        log(f"server on GPU {g} ready")
    return procs


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    # Kaggle may unpack the .gz on upload, so take whichever form is there.
    found_rows = sorted(Path("/kaggle/input").rglob("rows.jsonl*"))
    if not found_rows:
        listing = [str(x) for x in Path("/kaggle/input").rglob("*")][:50]
        raise SystemExit("no rows.jsonl in /kaggle/input; it holds: " + "; ".join(listing))
    rows_path = found_rows[0]
    src = rows_path.parent
    sys.path.insert(0, str(src))
    import trial_writer_v3 as writer  # the laptop's pipeline, shipped in the dataset

    batch = json.loads((src / "batch.json").read_text(encoding="utf-8"))
    opener = gzip.open if rows_path.suffix == ".gz" else open
    with opener(rows_path, "rt", encoding="utf-8") as fh:
        rows = [json.loads(line) for line in fh if line.strip()]
    hours = float(batch.get("hours", 8))
    log(f"batch {batch.get('batch_id')}: {len(rows):,} repos, up to {hours} h of writing")

    found = gpus()
    log("GPUs: " + ("; ".join(found) or "none"))
    if not found:
        raise SystemExit("no GPU on this session")
    t_setup = time.time()
    exe, libpath = unpack([fetch(u, h) for u, h in DOWNLOADS])
    model = fetch(*MODEL)
    procs = start_servers(exe, libpath, model, len(found))
    setup_s = time.time() - t_setup

    class PortCaller(writer.Caller):
        """writer.Caller, but for one server port (one per GPU) instead of the module's single PORT."""

        def __init__(self, port: int):
            super().__init__(ALIAS)
            self.port = port

        def chat(self, ctx, task, *, temperature=0.0, seed=writer.SEED, schema=None, max_tokens=120):
            body = {"model": self.model, "temperature": temperature, "max_tokens": max_tokens, "seed": seed,
                    "cache_prompt": True, "chat_template_kwargs": {"enable_thinking": False},
                    "messages": [{"role": "system", "content": writer.SYSTEM},
                                 {"role": "user", "content": ctx + "\n\n" + task}]}
            if schema:
                body["response_format"] = {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}}
            resp = writer.w.post(f"http://127.0.0.1:{self.port}/v1/chat/completions", body, 300)
            self.calls += 1
            tm = resp.get("timings") or {}
            self.prompt_tokens += tm.get("prompt_n") or 0
            self.gen_tokens += tm.get("predicted_n") or 0
            return resp["choices"][0]["message"].get("content") or ""

    work: queue.Queue = queue.Queue()
    for r in rows:
        work.put(r)
    lock = threading.Lock()
    out_path = OUT / "written.jsonl"
    stats = {"done": 0, "failed": 0, "wall": 0.0}
    t0 = time.time()
    stop_at = t0 + hours * 3600

    def worker(g: int) -> None:
        caller = PortCaller(BASE_PORT + g)
        while time.time() < stop_at:
            try:
                r = work.get_nowait()
            except queue.Empty:
                return
            caller.calls = 0
            try:
                rec = writer.pipeline(caller, r, VARIANT)
                line = {"full_name": rec["full_name"], "sentence": rec["sentence"], "source": rec["source"],
                        "note": rec.get("note"), "calls": rec["calls"], "wall_s": rec["wall_s"], "gpu": g}
                ok = True
            except Exception as exc:  # noqa: BLE001
                line = {"full_name": r["full_name"], "error": f"{type(exc).__name__}: {exc}"[:300], "gpu": g}
                ok = False
            with lock:
                with out_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(line, ensure_ascii=False) + "\n")
                if ok:
                    stats["done"] += 1
                    stats["wall"] += line["wall_s"]
                else:
                    stats["failed"] += 1
                n = stats["done"] + stats["failed"]
                if n % 50 == 0:
                    rate = stats["done"] / max(time.time() - t0, 1) * 3600
                    log(f"{n:,}/{len(rows):,} done, {stats['failed']} failed, {rate:,.0f} repos an hour")

    threads = [threading.Thread(target=worker, args=(g,), daemon=True)
               for g in range(len(found)) for _ in range(SLOTS)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    run_s = time.time() - t0
    for p in procs:
        p.terminate()
    summary = {"batch_id": batch.get("batch_id"), "rows": len(rows), "done": stats["done"], "failed": stats["failed"],
               "left": work.qsize(), "gpus": found, "slots_per_gpu": SLOTS, "setup_s": round(setup_s),
               "run_s": round(run_s), "repos_per_hour": round(stats["done"] / max(run_s, 1) * 3600),
               "avg_wall_s": round(stats["wall"] / max(stats["done"], 1), 1)}
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    log("summary: " + json.dumps(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
