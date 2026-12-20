"""Trial v3: get the best one-line card sentence out of Gemma 4, measured step by step.

Dev set: the 50 repos of the v1/v2 writer test (tuning happens here). Holdout: 50 more site repos drawn with
another seed, run once with the frozen pipeline and graded blind by someone else.

    python tools/checks/trial_writer_v3.py data                          # dev.json + holdout.json (read only DB)
    python tools/checks/trial_writer_v3.py run --variant A --model e2b_q4 # one variant on dev
    python tools/checks/trial_writer_v3.py run --variant C --set holdout  # the frozen pipeline, once
    python tools/checks/trial_writer_v3.py gemini --variant C --set dev   # optional Decision 2 check
    python tools/checks/trial_writer_v3.py review --variant A            # list sentences not read yet
    python tools/checks/trial_writer_v3.py table                         # the ablation table on dev
    python tools/checks/trial_writer_v3.py blind --variant C             # blind.jsonl + blind_key.json
    python tools/checks/trial_writer_v3.py html                          # compare.html

Variants (each adds to the one before):
    base  the v2 run (Gemma 4 E2B Q4_0, v2 prompt, 6,000 raw README characters, one call)
    A     better input: cleaned README up to 12,000 characters plus facts (files, manifests, topics, homepage)
    B     A plus a fact note first (what kind of thing it is, what it does, built with versus what it is)
    C     B plus a self check (Gemma lists and checks each claim, code checks the rules) and up to 3 rounds
          of rewrites with the reasons given, then the cleaned GitHub description as a marked fallback
    D     C but the first round is 4 candidates at temperature 0.7 plus the plain one, best by checks

Outputs go to data/trial/writer_test/v3/. One llama-server at a time on port 8091, 2 CPU threads, stopped at
the end of every run, also on an error.
"""
from __future__ import annotations

import argparse
import hashlib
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
sys.path.insert(0, str(Path(__file__).resolve().parent))
import trial_writer_test as w  # noqa: E402

OUT = ROOT / "data" / "trial" / "writer_test" / "v3"
DB = ROOT / "data" / "necromancer.db"
LLM = Path(r"D:\Launchers\OPENCODE\local-llm")
SERVER = LLM / "llama.cpp-b11459-cuda13.4" / "llama-server.exe"
PORT = 8091
SEED = 20261220
HOLDOUT_SEED = 20261221
README_CHARS = 12_000
CTX = 8192

MODELS = {
    "e2b_q4": {"label": "Gemma 4 E2B Q4_0", "file": LLM / "models" / "gemma-4-E2B-it" / "gemma-4-E2B-it-Q4_0.gguf"},
    "e2b_q8": {"label": "Gemma 4 E2B Q8_0", "file": LLM / "models" / "gemma-4-E2B-it" / "gemma-4-E2B-it-Q8_0.gguf"},
    "e4b_q4": {"label": "Gemma 4 E4B Q4_0", "file": LLM / "models" / "gemma-4-E4B-it" / "gemma-4-E4B-it-Q4_0.gguf"},
}
VARIANTS = {
    "A": {"note": False, "check": False, "candidates": 0},
    "B": {"note": True, "check": False, "candidates": 0},
    "C": {"note": True, "check": True, "candidates": 0},
    "D": {"note": True, "check": True, "candidates": 4},
    # D2: D plus a rule for commas in lists (a frequent slip) and some temperature on rewrite rounds, because
    # at temperature 0 a rewrite often comes back word for word the same.
    "D2": {"note": True, "check": True, "candidates": 4, "commas": True, "rewrite_temp": 0.6},
}
ROUNDS = 3


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

def _row(con, full_name: str) -> dict | None:
    r = con.execute("select full_name, description, language, topics, readme, summary, file_tree, deps, homepage "
                    "from repos where full_name = ?", (full_name,)).fetchone()
    if not r:
        return None
    full, desc, lang, topics, readme, summary, tree, deps, homepage = r
    try:
        t = json.loads(topics) if topics else []
    except ValueError:
        t = []
    return {"full_name": full, "description": desc or "", "language": lang or "",
            "topics": [str(x) for x in t] if isinstance(t, list) else [], "readme": readme or "",
            "bolt": (summary or "").strip(), "file_tree": tree or "", "deps": deps or "", "homepage": homepage or ""}


def make_data() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    dev_names = [r["full_name"] for r in w.load_repos()]
    dev = [_row(con, n) for n in dev_names]
    (OUT / "dev.json").write_text(json.dumps(dev, ensure_ascii=False, indent=1), encoding="utf-8")
    dest = OUT / "holdout.json"
    if dest.exists():
        print(f"dev.json rewritten; {dest.name} exists and is kept")
        return
    curated = {k.lower() for k in (json.loads(w.CURATED.read_text(encoding="utf-8")).get("repos") or {})}
    taken = {n.lower() for n in dev_names}
    rows = con.execute(
        "select full_name, readme from repos where classified_by = 'local:nemotron-bolt' "
        "and status in ('MAINTAINED','COMPLETE') and archived = 0 order by id").fetchall()
    pool = [n for n, readme in rows if n.lower() not in curated | taken and (readme or "").strip()]
    chosen = random.Random(HOLDOUT_SEED).sample(pool, 50)
    hold = [_row(con, n) for n in chosen]
    dest.write_text(json.dumps(hold, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"dev {len(dev)}; holdout {len(hold)} of {len(pool)} eligible (seed {HOLDOUT_SEED}), no overlap: "
          f"{not (taken & {n.lower() for n in chosen})}")


def load_set(name: str) -> list[dict]:
    return json.loads((OUT / f"{name}.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Cleaning the README and building the facts
# ---------------------------------------------------------------------------

DROP_SECTIONS = re.compile(
    r"^(install(ation|ing)?|setup and install\w*|licen[cs]e|contribut\w*|code of conduct|acknowledg\w*|"
    r"credits|thanks|sponsors?|backers|donat\w*|support( (the|this) project| us)?|funding|star history|"
    r"stargazers|changelog|change log|release notes|citation|cite|citing|authors?|maintainers?|contact|"
    r"table of contents|contents|toc|faq|security|community|discussion|feedback|roadmap|todo|to do)\b", re.I)
BADGE_HOSTS = re.compile(r"shields\.io|badge|travis-ci|circleci|codecov|coveralls|github\.com/.+/actions|"
                         r"img\.shields|badgen|readthedocs\.org/projects|pepy|npmjs\.com/package|pypi\.org/project|"
                         r"discord\.(gg|com)|twitter\.com|x\.com/|star-history|vercel\.com/button|deploy", re.I)


def clean_readme(text: str, limit: int = README_CHARS) -> str:
    t = text or ""
    t = re.sub(r"<!--.*?-->", "", t, flags=re.S)
    t = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", t, flags=re.S | re.I)
    t = re.sub(r"<img[^>]*>", "", t, flags=re.I)
    t = re.sub(r"<br\s*/?>", "\n", t, flags=re.I)
    t = re.sub(r"</?(p|div|h\d|li|ul|ol|table|tr|td|th|details|summary|center|section)[^>]*>", "\n", t, flags=re.I)
    t = re.sub(r"<[^>]+>", "", t)                                 # any other tag, keep the text
    t = re.sub(r"\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)", "", t)       # linked badges
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", t)                    # images
    t = re.sub(r"!\[[^\]]*\]\[[^\]]*\]", "", t)
    t = re.sub(r"^\s*\[[^\]]+\]:\s*\S+.*$", "", t, flags=re.M)    # reference link definitions
    t = re.sub(r"\[([^\]]+)\]\((?:[^()]|\([^)]*\))*\)", r"\1", t)  # [text](url) -> text
    t = re.sub(r"https?://\S+", "", t)
    t = html.unescape(t)
    out, skip_level, in_code, code = [], 0, False, []
    for line in t.splitlines():
        if line.strip().startswith(("```", "~~~")):
            if in_code:
                keep = code if len(code) <= 8 else code[:6] + ["[... code shortened ...]"]
                if skip_level == 0:
                    out += ["```"] + keep + ["```"]
                in_code, code = False, []
            else:
                in_code = True
            continue
        if in_code:
            code.append(line)
            continue
        m = re.match(r"^(#{1,6})\s*(.*?)\s*#*\s*$", line)
        if m:
            level, title = len(m.group(1)), re.sub(r"[^\w\s/&-]", "", m.group(2)).strip()
            if skip_level and level > skip_level:
                continue
            skip_level = level if DROP_SECTIONS.match(title) else 0
            if skip_level:
                continue
        elif skip_level:
            continue
        if BADGE_HOSTS.search(line) and len(re.sub(r"\W", "", line)) < 40:
            continue
        out.append(line.rstrip())
    t = "\n".join(out)
    t = re.sub(r"[ \t]+\n", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    if len(t) > limit:
        t = t[:limit].rsplit("\n", 1)[0] + "\n[... README cut here ...]"
    return t


def manifests(deps: str, cap: int = 30) -> list[str]:
    try:
        d = json.loads(deps) if deps else {}
    except ValueError:
        return []
    lines = []
    for fname, info in (d.items() if isinstance(d, dict) else []):
        if not isinstance(info, dict):
            continue
        names = list((info.get("dependencies") or {}).keys()) if isinstance(info.get("dependencies"), dict) \
            else list(info.get("dependencies") or [])
        head = f"{fname}" + (f" (package name \"{info['name']}\")" if info.get("name") else "")
        more = f", and {len(names) - cap} more" if len(names) > cap else ""
        lines.append(f"{head}: {', '.join(map(str, names[:cap])) or 'no dependencies listed'}{more}")
    return lines


def facts(r: dict) -> str:
    tree = [x.strip() for x in (r.get("file_tree") or "").split(",") if x.strip()]
    tree_s = ", ".join(tree[:60]) + (f", and {len(tree) - 60} more" if len(tree) > 60 else "")
    man = manifests(r.get("deps", ""))
    return "\n".join([
        f"Repository: {r['full_name']}",
        f"Language: {r['language'] or 'unknown'}",
        f"Topics: {', '.join(r['topics']) or 'none'}",
        f"GitHub description: {r['description'] or 'none'}",
        f"Homepage: {r['homepage'] or 'none'}",
        f"Top-level files: {tree_s or 'unknown'}",
        "Manifests: " + ("; ".join(man) if man else "none"),
    ])


def context(r: dict) -> str:
    readme = clean_readme(r["readme"])
    return f"PROJECT FACTS\n{facts(r)}\n\nREADME (cleaned):\n<<<\n{readme}\n>>>"


def clean_description(d: str) -> str:
    d = re.sub(r"https?://\S+", "", d or "")
    d = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]", "", d)
    d = d.replace("\u2014", ",").replace("\u2013", ",")
    d = re.sub(r"\s+-\s+", ", ", d)
    d = re.sub(r"\s+", " ", d).strip(" ,;:")
    if d and d[-1] not in ".!?":
        d += "."
    return d[:1].upper() + d[1:] if d else d


# ---------------------------------------------------------------------------
# Checks done by code
# ---------------------------------------------------------------------------

BAD_START_V3 = re.compile(r"^(this\b|it\b|it's\b|its\b|a project\b|an? open[- ]source project\b|the project\b|"
                          r"the repository\b|repository\b|project\b|here\b)", re.I)
HYPE_V3 = re.compile(w.HYPE.pattern[:-3] + r"|modern|elegant|amazing|awesome|premium|advanced|sleek|beautiful)\b",
                     re.I)
EMPTY_AUDIENCE = re.compile(r"\bfor (users|developers|people|everyone|anyone|learning purposes)\s*\.?$", re.I)


def _stem(x: str) -> str:
    for suf in ("ing", "ed", "es", "s"):
        if len(x) > 4 and x.endswith(suf):
            return x[:-len(suf)]
    return x


def _words(text: str) -> set[str]:
    return {_stem(x) for x in re.findall(r"[a-z0-9]+", (text or "").lower()) if x not in w._STOP}


def repeat_share(sentence: str, r: dict) -> float:
    """Share of the sentence's content words (stemmed, the project's own name left out) found in the description."""
    name = re.sub(r"([a-z])([A-Z])", r"\1 \2", r["full_name"].split("/")[-1])
    s = _words(sentence) - _words(re.sub(r"[-_.]", " ", name))
    d = _words(r["description"])
    return len(s & d) / len(s) if s and d else 0.0


NOT_ENGLISH = re.compile(r"[\u0400-\u04ff\u0600-\u06ff\u0900-\u097f\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def code_checks(sentence: str, r: dict) -> list[str]:
    fails = []
    if not sentence:
        return ["empty"]
    if NOT_ENGLISH.search(sentence):
        fails.append("not in English; write the sentence in English")
    if repeat_share(sentence, r) >= 0.75:
        fails.append("repeats the GitHub description; use the README and your own words")
    n = len(sentence.split())
    if n > 25:
        fails.append(f"too long ({n} words, at most 25)")
    if "\u2014" in sentence or "\u2013" in sentence or re.search(r"\s-\s", sentence):
        fails.append("has a dash")
    body = re.sub(r"\b(e\.g|i\.e|etc|vs|v\d+(\.\d+)*|[A-Z])\.", "X", sentence)
    if re.search(r"[.!?]\s+[A-Z]", body) or "\n" in sentence:
        fails.append("more than one sentence")
    m = BAD_START_V3.match(sentence)
    if m:
        fails.append(f"opens with \"{sentence.split()[0]}\"; open with the name, a noun phrase or a verb")
    h = HYPE_V3.search(sentence)
    if h:
        fails.append(f"hype word \"{h.group(0)}\"")
    if sentence.startswith(("#", "*", "-", "`")) or "**" in sentence or "`" in sentence:
        fails.append("markdown")
    if r["full_name"].lower() in sentence.lower():
        fails.append("uses the owner/name slug; use the project's plain name")
    if EMPTY_AUDIENCE.search(sentence):
        fails.append("ends with an empty audience; drop it or say who exactly")
    return fails


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

SYSTEM = ("You help write the one-line description shown on a card for an open source project, on a website "
          "that lists good projects. You read the project's facts and README carefully and state only what they "
          "support.")

KINDS = ["application", "website", "library", "framework", "command-line tool", "plugin or extension", "bot",
         "service or API", "template or starter", "example or demo", "tutorial or course", "coursework or exercise",
         "dataset or data files", "notebook or analysis", "configuration or setup", "documentation", "collection",
         "research code", "other"]
NOTE_SCHEMA = {"type": "object", "properties": {
    "kind": {"type": "string", "enum": KINDS},
    "name": {"type": "string"},
    "what_it_does": {"type": "string"},
    "for_whom": {"type": "string"},
    "built_with": {"type": "string"},
    "caution": {"type": "string"}},
    "required": ["kind", "name", "what_it_does", "for_whom", "built_with", "caution"]}
CHECK_SCHEMA = {"type": "object", "properties": {
    "claims": {"type": "array", "items": {"type": "object", "properties": {
        "claim": {"type": "string"}, "supported": {"type": "boolean"}}, "required": ["claim", "supported"]}},
    "problem": {"type": "string"}},
    "required": ["claims", "problem"]}

NOTE_TASK = (
    "TASK: Before writing anything, make a short fact note about this project from the facts and README above.\n"
    "kind: what the project itself IS. A repository that only holds a framework's default README (for example "
    "the stock Create React App or Angular CLI text) is a starter or an app built with that framework, not the "
    "framework. Coursework and exercises are coursework, not products.\n"
    "name: the project's own name as a person would say it. Never the name of a framework, template or "
    "organisation it uses. If the README title is only a framework default such as App2 or my-app, use the "
    "repository name.\n"
    "what_it_does: one short plain phrase in your own words, from the README. Do not copy the GitHub "
    "description.\n"
    "for_whom: who would use it, only if the README makes that clear; otherwise an empty string.\n"
    "built_with: languages, frameworks or tools it is built with or generated from. These are not what it is.\n"
    "caution: anything a careless reader could get wrong about it (for example a README that is mostly a "
    "framework's default text, or a project about X that is not itself X); otherwise an empty string.\n"
    "Reply with the JSON object only.")
NOTE_ENGLISH = ("\nWrite every field in English. If the project's name is not in Latin letters, give an English "
                "rendering of it.")

RULES = (
    "- Exactly one plain sentence in English, at most 25 words.\n"
    "- Open with the project's name, or with a plain noun phrase or a verb that says what it is.\n"
    "- Never open with \"This\", \"It\", \"A project that\" or \"The project\".\n"
    "- Say what it is and what it does. Add who it is for only when the README makes that clear; never an empty "
    "audience such as \"for users\" or \"for developers\" on its own.\n"
    "- Describe the project itself, not the framework, template or organisation it was built with.\n"
    "- Only state what the facts and README support. If unsure, say less.\n"
    "- Do not just restate the GitHub description; use the README and plain words of your own.\n"
    "- No hype words (powerful, seamless, robust, modern, elegant, advanced), no dashes, no markdown, no "
    "owner/name slugs.")


COMMA_RULE = "\n- Separate the items of a list with commas, and keep the grammar of a normal sentence."


def sentence_task(note: dict | None, commas: bool = False) -> str:
    head = "TASK: Write the card sentence for this project.\n"
    if note:
        head += "Fact note from a first read:\n" + json.dumps(note, ensure_ascii=False, indent=1) + "\n"
    return head + "Rules:\n" + RULES + (COMMA_RULE if commas else "") + "\nReply with the sentence only."


def check_task(sentence: str) -> str:
    return ("TASK: Check this card sentence against the facts and README above.\n"
            f"Sentence: \"{sentence}\"\n"
            "List the claims the sentence makes, one short claim each. The first claim is always what the sentence "
            "says the project is (for example \"is a Chrome extension\"); it is supported only if that is what "
            "this project itself is, not a framework, template or organisation it merely uses, and not a "
            "different kind of thing (coursework called a product, data called scripts). Then what it does, who "
            "it is for, what it uses or runs on. Set supported to true only if the facts or README clearly say "
            "it; a guess, a stretch or anything missing from them is false.\n"
            "problem: one short sentence naming the main problem, or an empty string if there is none.\n"
            "Reply with the JSON object only.")


def rewrite_task(sentence: str, reasons: list[str], note: dict | None, commas: bool = False) -> str:
    head = ""
    if note:
        head = "Fact note from a first read:\n" + json.dumps(note, ensure_ascii=False, indent=1) + "\n"
    return (f"TASK: Your earlier card sentence was: \"{sentence}\"\n{head}"
            "It has these problems:\n" + "\n".join(f"- {x}" for x in reasons) +
            "\nRead the README again and write a new sentence that fixes every problem.\nRules:\n" + RULES +
            (COMMA_RULE if commas else "") + "\nReply with the sentence only.")


# ---------------------------------------------------------------------------
# The server and calls
# ---------------------------------------------------------------------------

def start_server(model: str, log_path: Path) -> subprocess.Popen:
    gguf = MODELS[model]["file"]
    if not gguf.exists():
        raise SystemExit(f"model file missing: {gguf}")
    try:
        w.get(f"http://127.0.0.1:{PORT}/health", 2)
        raise SystemExit(f"something already answers on port {PORT}; not starting another server")
    except (urllib.error.URLError, OSError, ValueError):
        pass
    cmd = [str(SERVER), "-m", str(gguf), "--alias", model, "--host", "127.0.0.1", "--port", str(PORT),
           "-c", str(CTX), "-np", "1", "--jinja", "--reasoning", "off", "--reasoning-budget", "0",
           "--no-warmup", "--fit", "off", "-ngl", "999", "-t", "2", "-tb", "2"]
    log = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    print(f"server pid {proc.pid}, loading {gguf.name}", flush=True)
    t0 = time.time()
    while time.time() - t0 < 600:
        if proc.poll() is not None:
            raise SystemExit(f"server exited with {proc.returncode}; see {log_path}")
        try:
            if w.get(f"http://127.0.0.1:{PORT}/health", 2).get("status") == "ok":
                print(f"ready after {time.time() - t0:.0f} s", flush=True)
                return proc
        except (urllib.error.URLError, OSError, ValueError):
            pass
        time.sleep(2)
    w.stop_server(proc)
    raise SystemExit("server did not get ready in 10 minutes")


class Caller:
    def __init__(self, model: str):
        self.model = model
        self.calls = 0
        self.prompt_tokens = 0
        self.gen_tokens = 0

    def chat(self, ctx: str, task: str, *, temperature: float = 0.0, seed: int = SEED, schema: dict | None = None,
             max_tokens: int = 120) -> str:
        body = {"model": self.model, "temperature": temperature, "max_tokens": max_tokens, "seed": seed,
                "cache_prompt": True, "chat_template_kwargs": {"enable_thinking": False},
                "messages": [{"role": "system", "content": SYSTEM},
                             {"role": "user", "content": ctx + "\n\n" + task}]}
        if schema:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}}
        resp = w.post(f"http://127.0.0.1:{PORT}/v1/chat/completions", body, 180)
        self.calls += 1
        tm = resp.get("timings") or {}
        self.prompt_tokens += tm.get("prompt_n") or 0
        self.gen_tokens += tm.get("predicted_n") or 0
        return resp["choices"][0]["message"].get("content") or ""

    def json(self, ctx: str, task: str, schema: dict, max_tokens: int) -> dict:
        raw = self.chat(ctx, task, schema=schema, max_tokens=max_tokens)
        try:
            return json.loads(raw)
        except ValueError:
            m = re.search(r"\{.*\}", raw, re.S)
            return json.loads(m.group(0)) if m else {}


def one_sentence(raw: str) -> str:
    s = w.clean(raw)
    s = re.sub(r"^(sentence|card sentence|answer)\s*:\s*", "", s, flags=re.I).strip().strip('"').strip()
    return s


def gemma_check(c: Caller, ctx: str, sentence: str) -> dict:
    res = c.json(ctx, check_task(sentence), CHECK_SCHEMA, 400)
    claims = res.get("claims") or []
    bad = [x.get("claim", "") for x in claims if not x.get("supported", False)]
    return {"claims": claims, "unsupported": bad, "itself": True, "problem": res.get("problem", ""),
            "ok": bool(claims) and not bad}


HARD = ("empty", "not in English")


def reasons_for(code: list[str], chk: dict | None, r: dict | None = None, sentence: str = "") -> list[str]:
    out = []
    for c in code:
        if c.startswith("repeats") and r is not None:
            s = _words(sentence) & _words(r["description"])
            c += " (reused: " + ", ".join(sorted(s)[:12]) + "); say what it does with details from the README"
        out.append(c)
    if chk:
        for b in chk["unsupported"]:
            out.append(f"the README does not support: \"{b}\"")
        if not chk["itself"]:
            out.append("it does not describe the project itself" +
                       (f" ({chk['problem']})" if chk.get("problem") else ""))
        elif chk.get("problem") and chk["unsupported"]:
            out.append(chk["problem"])
    return out


def pipeline(c: Caller, r: dict, variant: str) -> dict:
    cfg = VARIANTS[variant]
    ctx = context(r)
    t0 = time.time()
    note = None
    if cfg["note"]:
        note = c.json(ctx, NOTE_TASK + (NOTE_ENGLISH if cfg.get("commas") else ""), NOTE_SCHEMA, 300)
    rounds = []
    if cfg["candidates"]:
        commas = cfg.get("commas", False)
        cands = [one_sentence(c.chat(ctx, sentence_task(note, commas)))]
        for k in range(cfg["candidates"]):
            cands.append(one_sentence(c.chat(ctx, sentence_task(note, commas), temperature=0.7, seed=SEED + 1 + k)))
        seen, scored = set(), []
        for s in cands:
            if s.lower() in seen:
                continue
            seen.add(s.lower())
            scored.append((len(code_checks(s, r)), len(s.split()), s))
        scored.sort()
        pick = None
        for _, _, s in scored:
            code = code_checks(s, r)
            if code:
                rounds.append({"round": 1, "sentence": s, "code": code, "check": None, "ok": False, "candidate": True})
                continue
            chk = gemma_check(c, ctx, s)
            rounds.append({"round": 1, "sentence": s, "code": [], "check": chk, "ok": chk["ok"], "candidate": True})
            if chk["ok"]:
                pick = s
                break
        if pick is None:
            worst = scored[0][2]
            last = next(x for x in rounds if x["sentence"] == worst)
            sentence = worst
            code, chk = last["code"], last["check"]
        else:
            sentence, code, chk = pick, [], rounds[-1]["check"]
        start_round = 2
    else:
        sentence = one_sentence(c.chat(ctx, sentence_task(note)))
        code = code_checks(sentence, r)
        chk = gemma_check(c, ctx, sentence) if cfg["check"] and not code else None
        ok = not code and (chk["ok"] if chk else True)
        rounds.append({"round": 1, "sentence": sentence, "code": code, "check": chk, "ok": ok})
        start_round = 2
    final, source = sentence, "model"
    if cfg["check"]:
        rnd = start_round
        while not rounds[-1]["ok"] and rnd <= ROUNDS:
            prev = rounds[-1]
            new = one_sentence(c.chat(ctx, rewrite_task(prev["sentence"],
                                                         reasons_for(prev["code"], prev["check"], r, prev["sentence"]),
                                                         note, cfg.get("commas", False)),
                                      temperature=cfg.get("rewrite_temp", 0.0), seed=SEED + 100 + rnd))
            code = code_checks(new, r)
            chk = gemma_check(c, ctx, new) if not code else None
            rounds.append({"round": rnd, "sentence": new, "code": code, "check": chk,
                           "ok": not code and bool(chk and chk["ok"])})
            rnd += 1
        good = [x for x in rounds if x["ok"]]
        # Only soft rule breaks (opening, length, a repeat of the description, ...) and no claim the README
        # does not back: keep the best such sentence, marked, rather than fall back.
        soft = sorted((x for x in rounds if x["code"] and not any(c.startswith(HARD) for c in x["code"])
                       and not (x["check"] and x["check"]["unsupported"])), key=lambda x: len(x["code"]))
        if not good and soft:
            best = soft[0]
            if best["check"] is None:
                best["check"] = gemma_check(c, ctx, best["sentence"])
            if best["check"]["ok"]:
                final, source = best["sentence"], "model, soft: " + "; ".join(x.split(";")[0] for x in best["code"])
        if good:
            final = good[-1]["sentence"]
        elif source.startswith("model, soft"):
            pass
        else:
            fb = clean_description(r["description"])
            if fb and not (cfg.get("commas") and NOT_ENGLISH.search(fb)):
                final, source = fb, "fallback: GitHub description"
            else:
                best = min(rounds, key=lambda x: len(x["code"]) + len((x["check"] or {}).get("unsupported", [])))
                final, source = best["sentence"], "fallback: best attempt"
    return {"full_name": r["full_name"], "sentence": final, "source": source, "note": note, "rounds": rounds,
            "calls": c.calls, "wall_s": round(time.time() - t0, 2)}


def run(variant: str, model: str, set_name: str) -> None:
    repos = load_set(set_name)
    d = OUT / set_name
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{variant}_{model}.jsonl"
    done = set()
    if path.exists():
        done = {json.loads(x)["full_name"] for x in path.read_text(encoding="utf-8").splitlines() if x.strip()}
    todo = [r for r in repos if r["full_name"] not in done]
    if not todo:
        print(f"{path.name}: all {len(repos)} done")
        return
    proc = start_server(model, d / f"server_{variant}_{model}.log")
    errors = 0
    try:
        with path.open("a", encoding="utf-8") as fh:
            for i, r in enumerate(todo, 1):
                c = Caller(model)
                try:
                    rec = pipeline(c, r, variant)
                    errors = 0
                except (urllib.error.URLError, OSError, TimeoutError, KeyError, ValueError) as exc:
                    errors += 1
                    print(f"{r['full_name']}: failed ({exc})", flush=True)
                    with (d / f"errors_{variant}_{model}.txt").open("a", encoding="utf-8") as ef:
                        ef.write(f"{r['full_name']}\t{exc}\n")
                    if errors >= 3:
                        print("3 failures in a row; stopping this run", flush=True)
                        return
                    continue
                rec.update({"variant": variant, "model": model, "prompt_tokens": c.prompt_tokens,
                            "gen_tokens": c.gen_tokens, "code": code_checks(rec["sentence"], r)})
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                fh.flush()
                if set_name == "dev":
                    print(f"[{i}/{len(todo)}] {rec['wall_s']:5.1f} s {rec['calls']} calls {len(rec['rounds'])} rounds "
                          f"{rec['source'][:8]}  {r['full_name']}", flush=True)
                else:   # holdout: progress only, no sentences on screen
                    print(f"[{i}/{len(todo)}] {rec['wall_s']:5.1f} s {rec['calls']} calls", flush=True)
    finally:
        w.stop_server(proc)


# ---------------------------------------------------------------------------
# Optional: Gemini Decision 2 says whether the sentence matches the README
# ---------------------------------------------------------------------------

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/decisions"
GEMINI_CAP = 150
GEMINI_QUESTIONS = {"match": {"type": "choice", "criteria": {
    "MATCHES": "Everything the card sentence says is supported by the README, and it describes the project "
               "itself (not a framework, template or organisation it only uses).",
    "DOES_NOT_MATCH": "The card sentence says something the README does not support, gets the kind of project "
                      "wrong, or describes something other than the project itself."},
    "instructions": "Does the card sentence match the README?"}}


def gemini_count() -> int:
    p = OUT / "gemini_requests.jsonl"
    return sum(1 for _ in p.open(encoding="utf-8")) if p.exists() else 0


def gemini(variant: str, model: str, set_name: str, limit: int) -> None:
    sys.path.insert(0, str(ROOT / "src"))
    from necromancer.agents.providers import Env  # the project's own settings; the key is never printed
    key = Env().get("GEMINI_API_KEY")
    if not key:
        raise SystemExit("no GEMINI_API_KEY in the project settings")
    repos = {r["full_name"]: r for r in load_set(set_name)}
    recs = [json.loads(x) for x in (OUT / set_name / f"{variant}_{model}.jsonl").read_text(encoding="utf-8").splitlines()]
    log = OUT / "gemini_requests.jsonl"
    done = set()
    if log.exists():
        for x in log.read_text(encoding="utf-8").splitlines():
            j = json.loads(x)
            done.add((j["set"], j["full_name"], j["sentence"]))
    asked = 0
    for rec in recs:
        k = (set_name, rec["full_name"], rec["sentence"])
        if k in done:
            continue
        if gemini_count() >= GEMINI_CAP or asked >= limit:
            print(f"stop: {gemini_count()} requests used of {GEMINI_CAP}")
            break
        r = repos[rec["full_name"]]
        text = (f"{context(r)}\n\nCARD SENTENCE\n{rec['sentence']}")
        body = json.dumps({"model": "gemini-decision-2", "input": text, "questions": GEMINI_QUESTIONS}).encode()
        req = urllib.request.Request(GEMINI_URL, data=body, method="POST",
                                     headers={"x-goog-api-key": key, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                code, data = resp.status, json.load(resp)
        except urllib.error.HTTPError as e:
            code, data = e.code, {"error": e.read().decode("utf-8", "replace")[:300].replace(key, "<key>")}
        except (urllib.error.URLError, OSError, TimeoutError, ValueError) as e:
            code, data = 0, {"error": f"{type(e).__name__}"}
        p = ((data.get("answers") or {}).get("match") or {}).get("probabilities") or {}
        row = {"set": set_name, "variant": variant, "model": model, "full_name": rec["full_name"],
               "sentence": rec["sentence"], "http": code, "p_match": p.get("MATCHES"),
               "error": data.get("error") if code != 200 else None}
        with log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        asked += 1
        print(f"{code} p_match={p.get('MATCHES')}  {rec['full_name']}", flush=True)
        if code != 200 and code != 429 and code < 500:
            print(f"stop: the request was refused ({code}): {str(row['error'])[:200]}")
            break
        if code == 429:
            time.sleep(30)
        time.sleep(0.5)
    print(f"asked {asked}; {gemini_count()} of {GEMINI_CAP} used in all")


# ---------------------------------------------------------------------------
# Reading, the table, the blind file and the page
# ---------------------------------------------------------------------------

def review_path() -> Path:
    return OUT / "review_dev.json"


def load_review() -> dict:
    """My own read of dev sentences, keyed by repo|sentence: "" means fine, text names the problem."""
    p = review_path()
    rev = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    # The v2 read carries over for the same sentence.
    v2 = w.OUT / "v2"
    v2rev = json.loads((v2 / "review.json").read_text(encoding="utf-8")) if (v2 / "review.json").exists() else {}
    for line in (v2 / "answers_gemma.jsonl").read_text(encoding="utf-8").splitlines():
        a = json.loads(line)
        rev.setdefault(f"{a['full_name']}|{a['sentence']}", v2rev.get(f"gemma|{a['full_name']}", ""))
    return rev


def dev_records(variant: str, model: str) -> list[dict]:
    if variant == "base":
        out = []
        for line in (w.OUT / "v2" / "answers_gemma.jsonl").read_text(encoding="utf-8").splitlines():
            a = json.loads(line)
            out.append({"full_name": a["full_name"], "sentence": a["sentence"], "source": "model",
                        "wall_s": a["wall_s"], "calls": 1, "rounds": [], "prompt_tokens": a["prompt_n"]})
        return out
    p = OUT / "dev" / f"{variant}_{model}.jsonl"
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


def cmd_review(variant: str, model: str) -> None:
    rev = load_review()
    repos = {r["full_name"]: r for r in load_set("dev")}
    n = 0
    for rec in dev_records(variant, model):
        k = f"{rec['full_name']}|{rec['sentence']}"
        if k in rev:
            continue
        n += 1
        r = repos[rec["full_name"]]
        print(f"\n{rec['full_name']}  [{rec['source']}]  code: {code_checks(rec['sentence'], r) or 'ok'}\n"
              f"  DESC: {r['description'][:160]}\n  NOTE: {json.dumps(rec.get('note'), ensure_ascii=False)[:260]}\n"
              f"  >>> {rec['sentence']}")
    print(f"\n{n} sentences not read yet")


def summary(variant: str, model: str) -> dict:
    rev = load_review()
    repos = {r["full_name"]: r for r in load_set("dev")}
    recs = dev_records(variant, model)
    unread = [x for x in recs if f"{x['full_name']}|{x['sentence']}" not in rev]
    sound = [x for x in recs if not rev.get(f"{x['full_name']}|{x['sentence']}")]
    content = [x for x in sound if not any(f.startswith("repeats") for f in code_checks(x["sentence"],
                                                                                         repos[x["full_name"]]))]
    clean = [x for x in content if not code_checks(x["sentence"], repos[x["full_name"]])]
    model_written = [x for x in clean if not x["source"].startswith("fallback")]
    return {"variant": variant, "model": model, "n": len(recs), "unread": len(unread),
            "clean": len(clean), "clean_by_model": len(model_written), "content_sound": len(content),
            "fallbacks": sum(1 for x in recs if x["source"].startswith("fallback")),
            "soft": sum(1 for x in recs if x["source"].startswith("model, soft")),
            "s_per_repo": round(statistics.mean(x["wall_s"] for x in recs), 1) if recs else None,
            "median_s": round(statistics.median(x["wall_s"] for x in recs), 1) if recs else None,
            "calls": round(statistics.mean(x["calls"] for x in recs), 1) if recs else None}


ABLATION = [("base", "e2b_q4"), ("A", "e2b_q4"), ("B", "e2b_q4"), ("C", "e2b_q4"), ("D", "e2b_q4"), ("D2", "e2b_q4"),
            ("D2", "e4b_q4"),
            ("C", "e2b_q8"), ("D", "e2b_q8"), ("C", "e4b_q4"), ("D", "e4b_q4")]


def cmd_table() -> list[dict]:
    rows = [summary(v, m) for v, m in ABLATION if dev_records(v, m)]
    print(f"{'variant':8}{'model':8}{'n':>4}{'unread':>7}{'clean':>6}{'by model':>9}{'sound':>6}{'fallb':>6}"
          f"{'mean s':>7}{'med s':>6}{'calls':>6}")
    for s in rows:
        print(f"{s['variant']:8}{s['model']:8}{s['n']:4}{s['unread']:7}{s['clean']:6}{s['clean_by_model']:9}"
              f"{s['content_sound']:6}{s['fallbacks']:6}{s['s_per_repo']:7}{s['median_s']:6}{s['calls']:6}")
    (OUT / "ablation.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    return rows


def cmd_blind(variant: str, model: str) -> None:
    repos = {r["full_name"]: r for r in load_set("holdout")}
    recs = [json.loads(x) for x in (OUT / "holdout" / f"{variant}_{model}.jsonl").read_text(encoding="utf-8").splitlines()]
    rng = random.Random(HOLDOUT_SEED + 7)
    rows, key = [], {}
    for i, rec in enumerate(recs, 1):
        r = repos[rec["full_name"]]
        pair = [("pipeline", rec["sentence"]), ("bolt", r["bolt"])]
        rng.shuffle(pair)
        rid = f"h{i:02d}"
        rows.append({"id": rid, "full_name": r["full_name"], "language": r["language"],
                     "github_description": r["description"], "readme_excerpt": clean_readme(r["readme"], 4000),
                     "A": pair[0][1], "B": pair[1][1]})
        key[rid] = {"A": pair[0][0], "B": pair[1][0], "pipeline_source": rec["source"]}
    with (OUT / "blind.jsonl").open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    (OUT / "blind_key.json").write_text(json.dumps(key, indent=1), encoding="utf-8")
    print(f"wrote {len(rows)} rows to blind.jsonl and the key to blind_key.json")


def cmd_html(variant: str, model: str) -> None:
    def e(s) -> str:  # repo text can carry long dashes; the page shows them as plain hyphens
        return html.escape(str(s)).replace("\u2014", "-").replace("\u2013", "-")
    ablation = cmd_table()
    rev = load_review()

    def rounds_html(rec: dict) -> str:
        parts = []
        if rec.get("note"):
            n = rec["note"]
            parts.append(f"<div class=r><b>note</b> {e(n.get('kind', ''))}: {e(n.get('what_it_does', ''))}"
                         f" | built with: {e(n.get('built_with', ''))}"
                         + (f" | caution: {e(n['caution'])}" if n.get("caution") else "") + "</div>")
        for x in rec.get("rounds", []):
            why = list(x["code"])
            if x.get("check"):
                why += [f"unsupported: {u}" for u in x["check"]["unsupported"]]
                if not x["check"]["itself"]:
                    why.append("not the project itself")
            tag = "ok" if x["ok"] else "; ".join(why) or "not checked"
            parts.append(f"<div class=r>round {x['round']}{' (candidate)' if x.get('candidate') else ''}: "
                         f"{e(x['sentence'])} <span class={'g' if x['ok'] else 'b'}>{e(tag)}</span></div>")
        return "<details><summary>rounds</summary>" + "".join(parts) + "</details>" if parts else ""

    def table(set_name: str, recs: list[dict], show_review: bool) -> str:
        repos = {r["full_name"]: r for r in load_set(set_name)}
        base = {x["full_name"]: x for x in dev_records("base", "e2b_q4")} if set_name == "dev" else {}
        out = []
        for rec in recs:
            r = repos[rec["full_name"]]
            flag = rev.get(f"{rec['full_name']}|{rec['sentence']}", "") if show_review else ""
            code = code_checks(rec["sentence"], r)
            tags = "".join(f"<span class=b>{e(c)}</span>" for c in code)
            if flag:
                tags += f"<span class=f>{e(flag)}</span>"
            src = "" if rec["source"] == "model" else f"<span class=f>{e(rec['source'])}</span>"
            b2 = f"<div class=s2>v2: {e(base[rec['full_name']]['sentence'])}</div>" if rec["full_name"] in base else ""
            out.append(f"<tr><td><a href='https://github.com/{e(r['full_name'])}'>{e(r['full_name'])}</a>"
                       f"<div class=d>{e(r['description'][:200])}</div></td><td>{e(r['bolt'])}</td>"
                       f"<td>{e(rec['sentence'])} {src}{tags}{b2}{rounds_html(rec)}</td>"
                       f"<td>{rec['wall_s']} s, {rec['calls']} calls</td></tr>")
        return ("<table><tr><th>Repo</th><th>Bolt</th><th>Pipeline</th><th>Time</th></tr>" + "".join(out)
                + "</table>")

    abl = "".join(f"<tr><td>{s['variant']}</td><td>{MODELS[s['model']]['label']}</td><td>{s['clean']}</td>"
                  f"<td>{s['content_sound']}</td><td>{s.get('soft', 0)}</td><td>{s['fallbacks']}</td>"
                  f"<td>{s['s_per_repo']}</td><td>{s['calls']}</td></tr>" for s in ablation)
    dev = dev_records(variant, model)
    hp = OUT / "holdout" / f"{variant}_{model}.jsonl"
    hold = [json.loads(x) for x in hp.read_text(encoding="utf-8").splitlines()] if hp.exists() else []
    page = f"""<!doctype html><html lang=en><head><meta charset=utf-8>
<title>Writer test v3: Gemma, tuned</title><style>
body{{background:#060907;color:#F4EAD7;font:15px/1.5 system-ui,sans-serif;margin:24px auto;max-width:1300px;padding:0 16px}}
h1,h2{{color:#D9B45B;font-weight:600}} a{{color:#D9B45B}} table{{border-collapse:collapse;width:100%;margin:12px 0 32px}}
td,th{{border-bottom:1px solid #22302a;padding:8px;vertical-align:top;text-align:left}} th{{color:#D9B45B}}
.d,.s2{{color:#9aa39c;font-size:13px}} .b{{background:#5a1d1d;border-radius:4px;padding:1px 6px;margin-left:6px;font-size:12px}}
.f{{background:#5a4a1d;border-radius:4px;padding:1px 6px;margin-left:6px;font-size:12px}}
.g{{background:#1d4a2a;border-radius:4px;padding:1px 6px;margin-left:6px;font-size:12px}}
.r{{font-size:13px;color:#cfc6b4;margin:3px 0}} summary{{cursor:pointer;color:#9aa39c;font-size:13px}}
</style></head><body><h1>Writer test v3: Gemma, tuned</h1>
<p>Dev set: the same 50 repos as v1 and v2, used for tuning. Holdout: 50 other site repos, run once with the
frozen pipeline ({e(variant)}, {e(MODELS[model]['label'])}) and graded blind elsewhere, so no reading tags here.
Clean means no rule broken by code and nothing wrong on my reading; content sound ignores the opening and
length rules. Seconds are per repo, retries included.</p>
<h2>Ablation on dev</h2><table><tr><th>Variant</th><th>Model</th><th>Clean</th><th>Content sound</th>
<th>Kept with a soft rule break</th><th>Fallbacks</th><th>Seconds a repo</th><th>Calls a repo</th></tr>{abl}</table>
<p class=d>base: the v2 run. A: cleaned README up to 12,000 characters plus facts. B: plus a fact note first.
C: plus Gemma's claim check and up to 3 rounds of rewrites driven by the code checks. D: plus 4 candidates at
temperature 0.7. D2: plus a comma rule, warm rewrites, an English note and a fallback that never uses a
non-English description. Gemma's own claim check flagged no claim on any model. Gemini Decision 2, asked
whether each frozen dev sentence matches its README (50 requests, 49 answered), caught none of the 8 sentences
I marked bad at a 0.5 line and doubted 3 good ones, so it is not in the pipeline. The game on the same GPU
makes the seconds only roughly comparable between runs.</p>
<h2>Dev, frozen pipeline</h2>{table('dev', dev, True)}
<h2>Holdout, frozen pipeline</h2>{table('holdout', hold, False) if hold else '<p>Not run yet.</p>'}
</body></html>"""
    assert "\u2014" not in page and "\u2013" not in page
    (OUT / "compare.html").write_text(page, encoding="utf-8")
    print(f"wrote {OUT / 'compare.html'}")


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("data")
    for name in ("run", "gemini", "review", "blind", "html"):
        p = sub.add_parser(name)
        p.add_argument("--variant", default="C", choices=list(VARIANTS) + ["base"])
        p.add_argument("--model", default="e2b_q4", choices=list(MODELS))
        p.add_argument("--set", default="dev", choices=["dev", "holdout"])
        p.add_argument("--limit", type=int, default=50)
    sub.add_parser("table")
    a = ap.parse_args()
    if a.cmd == "data":
        make_data()
    elif a.cmd == "run":
        run(a.variant, a.model, a.set)
    elif a.cmd == "gemini":
        gemini(a.variant, a.model, a.set, a.limit)
    elif a.cmd == "review":
        cmd_review(a.variant, a.model)
    elif a.cmd == "table":
        cmd_table()
    elif a.cmd == "blind":
        cmd_blind(a.variant, a.model)
    elif a.cmd == "html":
        cmd_html(a.variant, a.model)


if __name__ == "__main__":
    main()
