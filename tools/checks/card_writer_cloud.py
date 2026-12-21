"""Card writer on Google's servers: a hosted model through the Gemini API, free tier (Gemini Flash-Lite or Gemma 4).

Same job as card_writer.py (one card sentence per site repo, written to repos.summary) but no local GPU.
One call per repo returns the fact note and the sentence together; the same code checks as the local
writer then run here, and only a sentence that fails them gets one rewrite call. A hard failure falls
back to the cleaned GitHub description (the summary is cleared), exactly like the local writer.

Commands:
  test  --n 50 --models gemma-4-31b-it,gemma-4-26b-a4b-it
        Rewrites n repos the local writer already did, side by side, into data/trial/card_writer_cloud/.
        Writes nothing to the database.
  run   [--models gemini-3.5-flash-lite,gemini-3.1-flash-lite] [--limit N] [--minutes M]
        Writes the site repos in Google's lane (card_writer.lane) that still have no sentence. Uses the first model
        until its daily limit, then the next; when all are used up it waits for the next Pacific day.
  quota Shows the limits Google has reported back so far.

Free tier seen in AI Studio on 21 Dec: Flash-Lite 3.5 and 3.1 each 15 a minute, 250K tokens a minute,
500 a day. Every 429 reply is logged with the quota Google names in it
(data/trial/card_writer_cloud/quota_seen.jsonl). A daily limit stops the run until the next Pacific day.
A STOP file in data/trial/card_writer_cloud/ halts it between repos (its own, not the local writer's).
The key is read through the project's own settings (Env) and never printed.
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import card_writer as cw  # noqa: E402
import trial_writer_v3 as writer  # noqa: E402
from necromancer.agents.providers import Env  # noqa: E402

OUT = ROOT / "data" / "trial" / "card_writer_cloud"
QUOTA_LOG = OUT / "quota_seen.jsonl"
URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
DEFAULT_MODELS = "gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemma-4-31b-it,gemma-4-26b-a4b-it"  # Gemma 4 as overflow; often overloaded
STOP = OUT / "STOP"
VARIANT = "cloud1"
MIN_GAP_S = 4.3  # 15 a minute on the free tier, with a little room; widened automatically on a per-minute 429

TASK = (
    "TASK: Read the project facts and README above, then reply with ONE JSON object with these fields:\n"
    "kind: what the project itself IS, one of: " + ", ".join(writer.KINDS) + ". A repository that only holds a "
    "framework's default README is a starter or an app built with that framework, not the framework. "
    "Coursework and exercises are coursework, not products.\n"
    "name: the project's own name as a person would say it, never the name of a framework, template or "
    "organisation it uses. If the README title is only a framework default such as my-app, use the repository "
    "name. If the name is not in Latin letters, give an English rendering.\n"
    "what_it_does: one short plain phrase in your own words, from the README.\n"
    "caution: anything a careless reader could get wrong about it, or an empty string.\n"
    "sentence: the card sentence. Rules:\n" + writer.RULES + "\n"
    "- Every claim in the sentence must be clearly stated in the facts or README. Leave out anything you are "
    "not sure of.\n"
    "Reply with the JSON object only, no code fences.")


class DailyLimit(Exception):
    pass


class Cloud:
    def __init__(self, model: str):
        self.model = model
        self.key = Env().get("GEMINI_API_KEY")
        if not self.key:
            raise SystemExit("no GEMINI_API_KEY in the project settings")
        self.gap = MIN_GAP_S
        self.last = 0.0
        self.calls = 0
        self.tokens_in = 0
        self.tokens_out = 0

    def _scrub(self, s: str) -> str:
        return s.replace(self.key, "***")

    def ask(self, prompt: str, temperature: float = 0.2, max_tokens: int = 1024) -> str:
        body = json.dumps({"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                           "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens}}).encode()
        for attempt in range(8):
            wait = self.last + self.gap - time.time()
            if wait > 0:
                time.sleep(wait)
            self.last = time.time()
            req = urllib.request.Request(URL.format(model=self.model), data=body, method="POST",
                                         headers={"Content-Type": "application/json", "x-goog-api-key": self.key})
            try:
                with urllib.request.urlopen(req, timeout=90) as r:
                    d = json.load(r)
            except urllib.error.HTTPError as e:
                text = self._scrub(e.read().decode("utf-8", "replace"))
                if e.code == 429:
                    self._on_429(text)
                    continue
                if e.code in (500, 502, 503, 504):
                    if attempt >= 2:
                        raise RuntimeError(f"HTTP {e.code} three times: the model is overloaded") from None
                    time.sleep(5)
                    continue
                raise RuntimeError(f"HTTP {e.code}: {text[:300]}") from None
            except (urllib.error.URLError, TimeoutError, OSError):
                if attempt >= 2:
                    raise
                time.sleep(5)
                continue
            self.calls += 1
            u = d.get("usageMetadata") or {}
            self.tokens_in += u.get("promptTokenCount") or 0
            self.tokens_out += u.get("candidatesTokenCount") or 0
            parts = ((d.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
            return "".join(p.get("text", "") for p in parts if not p.get("thought"))
        raise RuntimeError("gave up after 8 tries")

    def _on_429(self, text: str) -> None:
        try:
            err = json.loads(text).get("error", {})
        except ValueError:
            err = {}
        quotas, retry = [], None
        for det in err.get("details", []) or []:
            if det.get("@type", "").endswith("QuotaFailure"):
                for v in det.get("violations", []):
                    quotas.append({"id": v.get("quotaId"), "metric": v.get("quotaMetric"),
                                   "value": v.get("quotaValue"), "dims": v.get("quotaDimensions")})
            if det.get("@type", "").endswith("RetryInfo"):
                retry = det.get("retryDelay")
        OUT.mkdir(parents=True, exist_ok=True)
        with QUOTA_LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"utc": cw.utcnow(), "model": self.model, "quotas": quotas, "retry": retry,
                                 "message": (err.get("message") or "")[:300]}) + "\n")
        ids = " ".join(str(q.get("id")) for q in quotas)
        print(f"  429 from Google: {ids or err.get('message', '')[:120]} (retry {retry})", flush=True)
        if "PerDay" in ids or "per day" in (err.get("message") or "").lower():
            raise DailyLimit(ids)
        secs = 30.0
        if retry:
            try:
                secs = float(str(retry).rstrip("s")) + 1
            except ValueError:
                pass
        self.gap = min(self.gap * 1.5, 30.0)
        time.sleep(secs)


def parse_json(raw: str) -> dict:
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw)
    try:
        return json.loads(raw)
    except ValueError:
        m = re.search(r"\{.*\}", raw, re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except ValueError:
                pass
    return {}


def write_one(c: Cloud, r: dict) -> dict:
    ctx = writer.context(r)
    t0 = time.time()
    head = writer.SYSTEM + "\n\n" + ctx + "\n\n"
    ans = parse_json(c.ask(head + TASK))
    note = {k: ans.get(k, "") for k in ("kind", "name", "what_it_does", "caution")}
    sentence = writer.one_sentence(str(ans.get("sentence", "")))
    code = writer.code_checks(sentence, r)
    rounds = [{"sentence": sentence, "code": code}]
    if code:
        new = writer.one_sentence(c.ask(head + writer.rewrite_task(sentence, writer.reasons_for(code, None, r, sentence),
                                                                    note), temperature=0.3, max_tokens=200))
        code2 = writer.code_checks(new, r)
        rounds.append({"sentence": new, "code": code2})
        if len(code2) <= len(code):
            sentence, code = new, code2
    if not code:
        source = "model"
    elif not any(x.startswith(writer.HARD) for x in code):
        source = "model, soft: " + "; ".join(x.split(";")[0] for x in code)
    else:
        fb = writer.clean_description(r["description"])
        sentence, source = (fb, "fallback: GitHub description") if fb else (sentence, "fallback: best attempt")
    return {"full_name": r["full_name"], "sentence": sentence, "source": source, "note": note, "rounds": rounds,
            "calls": len(rounds), "wall_s": round(time.time() - t0, 2)}


def row(name: str) -> dict | None:
    con = cw.connect()
    try:
        return writer._row(con, name)
    finally:
        con.close()


def cmd_test(args) -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    local = [json.loads(x) for x in cw.WRITTEN.open(encoding="utf-8")]
    local = [x for x in local if x.get("model") == "e4b_q4" and x["source"] == "model"]
    random.seed(args.seed)
    picks = random.sample(local, args.n)
    models = args.models.split(",")
    out = OUT / f"test_{datetime.now():%Y%m%d_%H%M}.jsonl"
    stats = {m: {"n": 0, "s": 0.0, "calls": 0, "soft": 0, "fallback": 0, "failed": 0} for m in models}
    clouds = {m: Cloud(m) for m in models}
    for i, p in enumerate(picks, 1):
        r = row(p["full_name"])
        if r is None:
            continue
        rec = {"full_name": p["full_name"], "local": p["sentence"], "description": r["description"]}
        for m in models:
            try:
                res = write_one(clouds[m], r)
            except DailyLimit as e:
                print(f"{m}: daily limit reached ({e}); stopping the test", flush=True)
                return 1
            except Exception as e:  # noqa: BLE001
                stats[m]["failed"] += 1
                print(f"{m} {p['full_name']}: failed ({e})", flush=True)
                continue
            rec[m] = res["sentence"]
            rec[m + "_source"] = res["source"]
            s = stats[m]
            s["n"] += 1; s["s"] += res["wall_s"]; s["calls"] += res["calls"]
            s["soft"] += res["source"].startswith("model, soft")
            s["fallback"] += res["source"].startswith("fallback")
        with out.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        print(f"[{i}/{len(picks)}] {p['full_name']}", flush=True)
    for m, s in stats.items():
        n = max(s["n"], 1)
        c = clouds[m]
        print(f"{m}: {s['n']} done, {s['failed']} failed, {s['s'] / n:.1f} s a repo, {s['calls'] / n:.2f} calls a repo, "
              f"soft {s['soft']}, fallback {s['fallback']}, tokens in {c.tokens_in // n} / out {c.tokens_out // n} a repo",
              flush=True)
    print("saved", out)
    return 0


def next_pacific_midnight() -> float:
    pac = timezone(timedelta(hours=-8))
    now = datetime.now(pac)
    nxt = (now + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
    return nxt.timestamp()


def cmd_run(args) -> int:
    cw.VARIANT = VARIANT
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    clouds = {m: Cloud(m) for m in models}
    spent: set[str] = set()  # models whose daily limit is used up
    t_end = time.time() + args.minutes * 60 if args.minutes else None
    n = {"written": 0, "cleared": 0, "gone": 0, "failed": 0}

    def done(msg: str) -> int:
        print(msg, flush=True)
        print(", ".join(f"{k} {v}" for k, v in n.items()), flush=True)
        return 0

    while True:
        con = cw.connect()
        names = cw.todo(con, False)
        con.close()
        names = [x for x in names if cw.lane(x) == "google"]  # the other lane is Kaggle's
        if args.limit:
            names = names[:args.limit]
        if not names:
            print("nothing to write", flush=True)
            break
        print(f"{len(names)} repos to write on Google's servers ({', '.join(models)})", flush=True)
        errors = 0
        for i, name in enumerate(names, 1):
            if STOP.exists():
                return done("STOP file found; stopping")
            if t_end and time.time() > t_end:
                return done("time limit reached; stopping")
            live = [m for m in models if m not in spent]
            if not live:
                until = next_pacific_midnight()
                print(f"all daily limits used; waiting {(until - time.time()) / 3600:.1f} h for the next Pacific day",
                      flush=True)
                while time.time() < until:
                    if STOP.exists():
                        return done("STOP file found; stopping")
                    time.sleep(min(300, max(1, until - time.time())))
                spent.clear()
                break  # rebuild the list after the wait
            r = row(name)
            if r is None:
                n["gone"] += 1
                continue
            rec, used, last_exc = None, None, None
            for m in live:
                try:
                    rec, used = write_one(clouds[m], r), m
                    break
                except DailyLimit:
                    print(f"{m}: daily limit reached after {clouds[m].calls} calls; moving on", flush=True)
                    spent.add(m)
                except Exception as exc:  # noqa: BLE001
                    last_exc = exc
            if rec is None:
                if last_exc is None:
                    continue  # every model hit its daily limit on this repo; the loop above waits
                n["failed"] += 1
                print(f"{name}: failed ({last_exc})", flush=True)
                busy = "overloaded" in str(last_exc) or "timed out" in str(last_exc)
                if busy:
                    # Google's side is busy, not this repo's fault: wait and go on (the repo comes back next pass).
                    errors = 0
                    print("  Google is busy; waiting 2 minutes", flush=True)
                    for _ in range(24):
                        if STOP.exists():
                            return done("STOP file found; stopping")
                        time.sleep(5)
                    continue
                errors += 1
                if errors >= 5:
                    return done("5 failures in a row; stopping")
                continue
            errors = 0
            cw.MODEL = used
            n[cw.save(name, rec)] += 1
            print(f"[{i}/{len(names)}] {rec['wall_s']:5.1f} s {used} {name}: {rec['sentence']}", flush=True)
        else:
            if args.limit:
                break
    print(", ".join(f"{k} {v}" for k, v in n.items()), flush=True)
    return 0


def cmd_quota(_args) -> int:
    if not QUOTA_LOG.exists():
        print("no limit reported by Google yet")
        return 0
    seen = {}
    for line in QUOTA_LOG.open(encoding="utf-8"):
        d = json.loads(line)
        for q in d["quotas"]:
            seen[(d["model"], q["id"])] = (q["value"], d["utc"])
    for (m, qid), (v, utc) in sorted(seen.items()):
        print(f"{m}: {qid} = {v} (last seen {utc})")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("test")
    t.add_argument("--n", type=int, default=50)
    t.add_argument("--models", default="gemini-3.5-flash-lite,gemini-3.1-flash-lite")
    t.add_argument("--seed", type=int, default=21)
    r = sub.add_parser("run")
    r.add_argument("--models", default=DEFAULT_MODELS)
    r.add_argument("--limit", type=int, default=0)
    r.add_argument("--minutes", type=float, default=0)
    sub.add_parser("quota")
    args = ap.parse_args(argv)
    return {"test": cmd_test, "run": cmd_run, "quota": cmd_quota}[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
