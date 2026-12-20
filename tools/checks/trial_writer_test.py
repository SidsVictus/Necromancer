"""Trial: can a model smaller than Bolt write the one-line card sentence for the site?

Three small open-weight models each write one sentence for the same 50 site repos (local Bolt
MAINTAINED or COMPLETE, a fixed random draw), next to the summary Bolt already wrote. One model at
a time, on the CPU first, at low priority with half the cores, so the machine stays usable.

    python tools/checks/trial_writer_test.py pick                     # draw the 50 repos (once)
    python tools/checks/trial_writer_test.py run --model qwen08       # cpu by default; resumes
    python tools/checks/trial_writer_test.py run --model gemma --device gpu
    python tools/checks/trial_writer_test.py html                     # compare.html + results.json

Everything goes to data/trial/writer_test/. The database is opened read only. The server this
starts is stopped when the run ends, also on an error or Ctrl+C.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import random
import re
import sqlite3
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "data" / "trial" / "writer_test"
DB = ROOT / "data" / "necromancer.db"
CURATED = ROOT / "src" / "necromancer" / "export" / "curated.json"
LLM = Path(r"D:\Launchers\OPENCODE\local-llm")
SERVER = LLM / "llama.cpp-b11459-cuda13.4" / "llama-server.exe"
PORT = 8091                      # not Bolt's 8080, so nothing else can answer by mistake
SEED = 20261220
N = 50
README_CHARS = 6000
CPU_THREADS = 4                  # half of the 8 physical cores
TOO_SLOW_S = 180                 # a repo slower than this on the CPU means: use the GPU

MODELS = {
    "gemma": {"label": "Gemma 4 E2B (Q4_0)", "file": LLM / "models" / "gemma-4-E2B-it" / "gemma-4-E2B-it-Q4_0.gguf"},
    "qwen2": {"label": "Qwen 3.5 2B (Q4_K_M)", "file": LLM / "models" / "qwen3.5-2b" / "Qwen3.5-2B-Q4_K_M.gguf"},
    "qwen08": {"label": "Qwen 3.5 0.8B (Q4_K_M)", "file": LLM / "models" / "qwen3.5-0.8b" / "Qwen3.5-0.8B-Q4_K_M.gguf"},
}

# Prompt v1 put two example sentences inline, and the small models copied them word for word (15 of 50 for
# Qwen 0.8B, 7 of 37 for Qwen 2B). Its results are kept in data/trial/writer_test/v1/.
SYSTEM_V1 = (
    "You write the one-line description shown on a card for an open source project. "
    "Write exactly one plain sentence that says what the project does and who it is for.\n"
    "Rules:\n"
    "- At most 25 words.\n"
    "- Start with a verb or a plain noun phrase, like these: "
    "\"Reads D4 coverage files from Python, such as mean depth over a genomic region.\" "
    "\"A web interface for managing a SaltStack server and its minions.\"\n"
    "- Do not start with \"This repository\", \"This project\", \"This is\" or \"It\".\n"
    "- No hype words such as powerful, seamless, blazing, robust or cutting-edge.\n"
    "- No em dashes or en dashes. Use commas instead.\n"
    "- Only say what the README supports. If unsure, say less.\n"
    "Reply with the sentence only."
)
# Prompt v2: the style in words only, no example sentences to copy, and no parroting the description.
SYSTEM_V2 = (
    "You write the one-line description shown on a card for an open source project. "
    "Write exactly one plain sentence that says what the project does and who it is for.\n"
    "Rules:\n"
    "- At most 25 words.\n"
    "- Start with a verb or a plain noun phrase that names what the project is.\n"
    "- Do not start with \"This repository\", \"This project\", \"This is\" or \"It\".\n"
    "- No hype words such as powerful, seamless, blazing, robust or cutting-edge.\n"
    "- No em dashes or en dashes. Use commas instead.\n"
    "- Only say what the README supports. If unsure, say less.\n"
    "- Do not just repeat the GitHub description. Use the README and say it in plain words of your own.\n"
    "Reply with the sentence only."
)
PROMPTS = {"v1": SYSTEM_V1, "v2": SYSTEM_V2}
PROMPT = "v2"
SYSTEM = PROMPTS[PROMPT]
RUN_DIR = OUT / PROMPT


def use_prompt(version: str) -> None:
    global PROMPT, SYSTEM, RUN_DIR
    PROMPT, SYSTEM, RUN_DIR = version, PROMPTS[version], OUT / version

HYPE = re.compile(r"\b(powerful|seamless(ly)?|blazing|cutting[- ]edge|revolutionary|robust|effortless(ly)?|"
                  r"ultimate|state[- ]of[- ]the[- ]art|next[- ]gen(eration)?|game[- ]chang\w*|world[- ]class)\b", re.I)
BAD_START = re.compile(r"^(this (repository|repo|project|is)|it\b)", re.I)
THINK = re.compile(r"<think>.*?</think>", re.S | re.I)
# Words from the two example sentences in SYSTEM. None of the 50 test repos is about these, so a hit means
# the model copied the example instead of describing the repo.
EXAMPLE_COPY = re.compile(r"\b(saltstack|minions|d4 coverage|genomic region|mean depth)\b", re.I)


# ---------- the 50 repos ----------

def pick() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    dest = OUT / "repos.json"
    if dest.exists():
        print(f"{dest} exists; delete it to draw again")
        return
    curated = {k.lower() for k in (json.loads(CURATED.read_text(encoding="utf-8")).get("repos") or {})}
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    rows = con.execute(
        "select full_name, description, language, topics, readme, summary from repos "
        "where classified_by = 'local:nemotron-bolt' and status in ('MAINTAINED','COMPLETE') "
        "and archived = 0 order by id").fetchall()
    rows = [r for r in rows if r[0].lower() not in curated and (r[4] or "").strip()]
    chosen = random.Random(SEED).sample(rows, N)
    repos = []
    for full, desc, lang, topics, readme, summary in chosen:
        try:
            t = json.loads(topics) if topics else []
        except ValueError:
            t = []
        repos.append({"full_name": full, "description": desc or "", "language": lang or "",
                      "topics": [str(x) for x in t] if isinstance(t, list) else [],
                      "readme": (readme or "")[:README_CHARS], "bolt": summary or ""})
    dest.write_text(json.dumps(repos, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"drew {len(repos)} of {len(rows)} eligible repos (seed {SEED}) -> {dest}")


def load_repos() -> list[dict]:
    return json.loads((OUT / "repos.json").read_text(encoding="utf-8"))


def user_message(r: dict) -> str:
    return (f"Name: {r['full_name']}\nLanguage: {r['language'] or 'unknown'}\n"
            f"Topics: {', '.join(r['topics']) or 'none'}\nGitHub description: {r['description'] or 'none'}\n\n"
            f"README (trimmed):\n{r['readme']}")


# ---------- checks ----------

def clean(text: str) -> str:
    text = THINK.sub("", text or "").strip()
    text = text.strip().strip('"').strip("'").strip()
    return re.sub(r"\s+", " ", text)


_STOP = {"a", "an", "the", "and", "or", "for", "of", "to", "in", "on", "with", "by", "from", "it", "its", "is",
          "that", "this", "your", "you", "all", "as", "at", "be", "them", "their", "into", "provides", "lets"}


def _content(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if w not in _STOP}


def repeats(sentence: str, description: str) -> bool:
    """Most of the sentence's words are already in the GitHub description."""
    s, d = _content(sentence), _content(description)
    return bool(d) and len(s) >= 4 and len(s & d) / len(s) >= 0.8


def checks(sentence: str, description: str = "") -> list[str]:
    fails = []
    if not sentence:
        return ["empty"]
    if repeats(sentence, description):
        fails.append("repeats the description")
    words = len(sentence.split())
    if words > 25:
        fails.append(f"long ({words} words)")
    if "\u2014" in sentence or "\u2013" in sentence:
        fails.append("dash")
    # More than one sentence: an end mark followed by a capital, ignoring common abbreviations.
    body = re.sub(r"\b(e\.g|i\.e|etc|vs|v\d+(\.\d+)*)\.", "X", sentence)
    if re.search(r"[.!?]\s+[A-Z]", body):
        fails.append("more than one sentence")
    if BAD_START.search(sentence):
        fails.append("bad start")
    if HYPE.search(sentence):
        fails.append("hype word")
    if sentence.startswith(("#", "*", "-")) or "**" in sentence:
        fails.append("markdown")
    if EXAMPLE_COPY.search(sentence):
        fails.append("copies the prompt's example")
    return fails


# ---------- the server ----------

def get(url: str, timeout: float = 5):
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def post(url: str, body: dict, timeout: float):
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def start_server(model: str, device: str) -> subprocess.Popen:
    gguf = MODELS[model]["file"]
    if not gguf.exists():
        sys.exit(f"model file missing: {gguf}")
    try:
        get(f"http://127.0.0.1:{PORT}/health", 2)
        sys.exit(f"something already answers on port {PORT}; not starting another server")
    except (urllib.error.URLError, OSError, ValueError):
        pass
    cmd = [str(SERVER), "-m", str(gguf), "--alias", model, "--host", "127.0.0.1", "--port", str(PORT),
           "-c", "4096", "-np", "1", "--jinja", "--reasoning", "off", "--reasoning-budget", "0",
           "--no-warmup", "--fit", "off"]
    env = dict(os.environ)
    if device == "cpu":
        cmd += ["-dev", "none", "-ngl", "0", "-t", str(CPU_THREADS), "-tb", str(CPU_THREADS), "--prio", "-1"]
        env["CUDA_VISIBLE_DEVICES"] = "-1"
    else:
        # Every layer on the GPU and only 2 CPU threads, so the CPU stays free for whatever else runs.
        cmd += ["-ngl", "999", "-t", "2", "-tb", "2"]
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    log = (RUN_DIR / f"server_{model}_{device}.log").open("w", encoding="utf-8")
    flags = subprocess.CREATE_NO_WINDOW | (subprocess.BELOW_NORMAL_PRIORITY_CLASS if device == "cpu" else 0)
    proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            env=env, creationflags=flags)
    print(f"server pid {proc.pid} ({device}), loading {gguf.name}")
    t0 = time.time()
    while time.time() - t0 < 600:
        if proc.poll() is not None:
            sys.exit(f"server exited with {proc.returncode}; see {log.name}")
        try:
            if get(f"http://127.0.0.1:{PORT}/health", 2).get("status") == "ok":
                print(f"ready after {time.time() - t0:.0f} s")
                return proc
        except (urllib.error.URLError, OSError, ValueError):
            pass
        time.sleep(2)
    stop_server(proc)
    sys.exit("server did not get ready in 10 minutes")


def stop_server(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            proc.wait(15)
        except subprocess.TimeoutExpired:
            pass
    print(f"server pid {proc.pid} stopped")


def ask(model: str, r: dict, timeout: float) -> dict:
    body = {"model": model, "temperature": 0, "max_tokens": 120, "seed": SEED,
            "chat_template_kwargs": {"enable_thinking": False},
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user_message(r)}]}
    t0 = time.time()
    resp = post(f"http://127.0.0.1:{PORT}/v1/chat/completions", body, timeout)
    wall = time.time() - t0
    msg = resp["choices"][0]["message"]
    raw = msg.get("content") or ""
    tm = resp.get("timings") or {}
    return {"raw": raw, "reasoning": bool(msg.get("reasoning_content")), "wall_s": round(wall, 2),
            "prompt_n": tm.get("prompt_n"), "prompt_tps": tm.get("prompt_per_second"),
            "gen_n": tm.get("predicted_n"), "gen_tps": tm.get("predicted_per_second")}


def run(model: str, device: str, limit: int) -> None:
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    repos = load_repos()[: limit or None]
    path = RUN_DIR / f"answers_{model}.jsonl"
    done = set()
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                done.add(json.loads(line)["full_name"])
            except (ValueError, KeyError):
                pass
    todo = [r for r in repos if r["full_name"] not in done]
    if not todo:
        print(f"{model}: all {len(repos)} done")
        return
    proc = start_server(model, device)
    try:
        errors = 0
        with path.open("a", encoding="utf-8") as fh:
            for i, r in enumerate(todo, 1):
                try:
                    a = ask(model, r, TOO_SLOW_S if device == "cpu" else 300)
                    errors = 0
                except (urllib.error.URLError, OSError, TimeoutError, KeyError, ValueError) as exc:
                    if device == "cpu":
                        print(f"{r['full_name']}: no answer in {TOO_SLOW_S} s on the cpu ({exc}); stop, use the gpu")
                        return
                    errors += 1
                    print(f"{r['full_name']}: failed ({exc})")
                    (RUN_DIR / f"errors_{model}.txt").open("a", encoding="utf-8").write(f"{r['full_name']}\t{exc}\n")
                    if errors >= 3:
                        print(f"{model}: 3 failures in a row; giving up on this model")
                        return
                    continue
                sentence = clean(a["raw"])
                rec = {"full_name": r["full_name"], "model": model, "device": device, "prompt": PROMPT,
                       "sentence": sentence, "fails": checks(sentence, r["description"]), **a}
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                fh.flush()
                print(f"[{i}/{len(todo)}] {a['wall_s']:5.1f} s  pp {a['prompt_tps'] or 0:6.1f} t/s  "
                      f"tg {a['gen_tps'] or 0:5.1f} t/s  {r['full_name']}: {sentence[:90]}")
    finally:
        stop_server(proc)


# ---------- the page ----------

def answers(model: str, descriptions: dict[str, str]) -> dict[str, dict]:
    path = RUN_DIR / f"answers_{model}.jsonl"
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
                rec["fails"] = checks(rec.get("sentence", ""), descriptions.get(rec["full_name"], ""))  # today's checks
                out[rec["full_name"]] = rec
            except (ValueError, KeyError):
                pass
    return out


def build_html() -> None:
    repos = load_repos()
    descriptions = {r["full_name"]: r["description"] for r in repos}
    by_model = {m: answers(m, descriptions) for m in MODELS}
    review_path = RUN_DIR / "review.json"
    review = json.loads(review_path.read_text(encoding="utf-8")) if review_path.exists() else {}
    bolt_fails = {r["full_name"]: checks(clean(r["bolt"]), r["description"]) for r in repos}

    stats = []
    for m, spec in MODELS.items():
        allrecs = list(by_model[m].values())
        if not allrecs:
            stats.append({"model": m, "label": spec["label"], "done": 0})
            continue
        # One row per model and device: CPU and GPU speeds are not comparable.
        for device in sorted({x["device"] for x in allrecs}):
            recs = [x for x in allrecs if x["device"] == device]
            med = lambda k: round(statistics.median([x[k] for x in recs if x.get(k)]), 1) if any(x.get(k) for x in recs) else None
            kinds: dict[str, int] = {}
            for x in recs:
                for f in x["fails"]:
                    key = f.split(" (")[0]
                    kinds[key] = kinds.get(key, 0) + 1
            stats.append({"model": m, "label": spec["label"], "device": [device],
                          "done": len(recs), "median_s": med("wall_s"), "median_prompt_tps": med("prompt_tps"),
                          "median_gen_tps": med("gen_tps"), "median_prompt_tokens": med("prompt_n"),
                          "rule_fails": sum(1 for x in recs if x["fails"]), "rule_fail_kinds": kinds,
                          "flagged_by_reader": sum(1 for x in recs if review.get(f"{m}|{x['full_name']}")),
                          "size_bytes": spec["file"].stat().st_size if spec["file"].exists() else None})
    bolt_flagged = sum(1 for r in repos if review.get(f"bolt|{r['full_name']}"))
    bolt_rule = sum(1 for v in bolt_fails.values() if v)

    results = {"repos": len(repos), "seed": SEED, "prompt": PROMPT, "system_prompt": SYSTEM, "models": stats,
               "bolt": {"rule_fails": bolt_rule, "flagged_by_reader": bolt_flagged},
               "answers": {m: list(by_model[m].values()) for m in MODELS}, "review": review}
    (RUN_DIR / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")

    e = html.escape

    def cell(name: str, sentence: str, fails: list[str], note: str | None) -> str:
        tags = "".join(f'<span class="tag bad">{e(f)}</span>' for f in fails)
        if note:
            tags += f'<span class="tag flag">{e(note)}</span>'
        return (f'<div class="row"><div class="who">{e(name)}</div>'
                f'<div class="say">{e(sentence) or "<i>no answer</i>"}{tags}</div></div>')

    rows = []
    for s in stats:
        if not s.get("done"):
            rows.append(f"<tr><td>{e(s['label'])}</td><td colspan=7>not run</td></tr>")
            continue
        rows.append(
            f"<tr><td>{e(s['label'])}</td><td>{e(', '.join(s['device']))}</td><td>{s['done']}</td>"
            f"<td>{s['median_s']}</td><td>{s['median_prompt_tps']}</td><td>{s['median_gen_tps']}</td>"
            f"<td>{s['rule_fails']}</td><td>{s['flagged_by_reader']}</td></tr>")
    rows.append(f"<tr><td>Bolt (existing)</td><td>gpu, earlier</td><td>{len(repos)}</td><td></td><td></td><td></td>"
                f"<td>{bolt_rule}</td><td>{bolt_flagged}</td></tr>")

    blocks = []
    for r in repos:
        fn = r["full_name"]
        parts = [f'<h3><a href="https://github.com/{e(fn)}">{e(fn)}</a></h3>',
                 f'<p class="desc">GitHub: {e(r["description"]) or "<i>no description</i>"}</p>',
                 cell("Bolt", clean(r["bolt"]), bolt_fails[fn], review.get(f"bolt|{fn}"))]
        for m, spec in MODELS.items():
            rec = by_model[m].get(fn)
            parts.append(cell(spec["label"], rec["sentence"] if rec else "", rec["fails"] if rec else [],
                              review.get(f"{m}|{fn}")))
        blocks.append('<section class="repo">' + "".join(parts) + "</section>")

    common = ("Red tags are rule breaks found by code. Gold tags are my own read: a claim the README does not "
              "back, a copied or vague sentence, or one that only repeats the GitHub description. Bolt wrote its "
              "sentences earlier under a different prompt, so most of its \"bad start\" tags are its habit of "
              "opening with \"It provides\".")
    if PROMPT == "v1":
        note = (f"{len(repos)} site repos (local Bolt kept them), drawn at random with a fixed seed. Prompt v1 had two "
                "example sentences inline, and the small models copied them. The run started on the CPU while a game "
                "was running, moved to the GPU after 4 repos, and was paused when the game lagged. " + common)
    else:
        note = (f"The same {len(repos)} site repos as before, drawn at random with a fixed seed. Prompt v2 has the same "
                "rules as v1 with no example sentences (v1's models copied them), plus: do not just repeat the GitHub "
                "description. All three models ran on the GPU with every layer on it and 2 CPU threads, one at a "
                "time, on mains power, while a game also used the GPU. " + common)
    note = e(note)
    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Writer test: one sentence per repo</title>
<style>
body{{background:#060907;color:#F4EAD7;font:16px/1.55 system-ui,Segoe UI,sans-serif;margin:0;padding:32px 20px}}
main{{max-width:1000px;margin:0 auto}} h1{{font-weight:500;letter-spacing:.02em}}
a{{color:#74AD80}} .note{{color:#BEB6A4;max-width:760px}}
table{{border-collapse:collapse;margin:18px 0 30px;font-size:14px;width:100%}}
th,td{{border-bottom:1px solid #1d2622;padding:7px 9px;text-align:left}} th{{color:#BEB6A4;font-weight:500}}
.repo{{border-top:1px solid #1d2622;padding:14px 0 10px}} h3{{margin:0 0 4px;font-size:17px;font-weight:500}}
.desc{{color:#8A8676;margin:0 0 8px;font-size:14px}}
.row{{display:grid;grid-template-columns:190px 1fr;gap:12px;padding:3px 0}}
.who{{color:#BEB6A4;font-size:13px;padding-top:2px}} .say{{font-size:15px}}
.tag{{display:inline-block;margin-left:8px;font-size:11px;padding:1px 7px;border-radius:9px;vertical-align:1px}}
.bad{{background:#3a1f1f;color:#e8b4a8}} .flag{{background:#3a3020;color:#D8A65E}}
@media(max-width:600px){{.row{{grid-template-columns:1fr;gap:0}}}}
</style></head><body><main>
<h1>Writer test: one sentence per repo (prompt {PROMPT})</h1>
<p class="note">{note}</p>
<table><tr><th>Model</th><th>Ran on</th><th>Repos</th><th>Median seconds a repo</th><th>Prompt tokens/s</th>
<th>Written tokens/s</th><th>Rule breaks</th><th>Flagged on reading</th></tr>
{''.join(rows)}</table>
{''.join(blocks)}
</main></body></html>
"""
    (RUN_DIR / "compare.html").write_text(page, encoding="utf-8")
    print(f"wrote {RUN_DIR / 'compare.html'} and results.json")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pick")
    r = sub.add_parser("run")
    r.add_argument("--model", choices=list(MODELS), required=True)
    r.add_argument("--device", choices=["cpu", "gpu"], default="cpu")
    r.add_argument("--limit", type=int, default=0)
    r.add_argument("--prompt", choices=list(PROMPTS), default="v2")
    h = sub.add_parser("html")
    h.add_argument("--prompt", choices=list(PROMPTS), default="v2")
    a = ap.parse_args()
    if hasattr(a, "prompt"):
        use_prompt(a.prompt)
    if a.cmd == "pick":
        pick()
    elif a.cmd == "run":
        run(a.model, a.device, a.limit)
    else:
        build_html()
    return 0


if __name__ == "__main__":
    sys.exit(main())
