"""Writer test v4: 100 fresh repos (50 census, 50 sampler), the frozen D2 writer on two Gemma models, and
Gemini Decision 2 verdicts on the same repos. Nothing is written to the database.

  python tools/checks/trial_writer_v4.py sample            # v4/sample.json (fixed seed)
  python tools/checks/trial_writer_v4.py write --model e2b_q4
  python tools/checks/trial_writer_v4.py judge             # Gemini, at most 2 requests a minute
  python tools/checks/trial_writer_v4.py blind             # v4/blind.jsonl and v4/blind_key.json
  python tools/checks/trial_writer_v4.py stats

The writer is loaded from the frozen copy data/trial/writer_test/v3/frozen_pipeline_trial_writer_v3.py and
used unchanged; only the loop around it (which repos, where the output goes) is new.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import random
import sqlite3
import statistics
import sys
import time
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHECKS = Path(__file__).resolve().parent
sys.path.insert(0, str(CHECKS))
FROZEN_PATH = ROOT / "data" / "trial" / "writer_test" / "v3" / "frozen_pipeline_trial_writer_v3.py"
OUT = ROOT / "data" / "trial" / "writer_test" / "v4"
DB = ROOT / "data" / "necromancer.db"
SEED = 20261222
PER_SOURCE = 50
GEMINI_MAX = 110
GEMINI_GAP_S = 31          # at most 2 requests a minute


def frozen():
    spec = importlib.util.spec_from_file_location("frozen_writer_v3", FROZEN_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def taken_names() -> set[str]:
    v3 = ROOT / "data" / "trial" / "writer_test" / "v3"
    names = set()
    for f in (v3 / "dev.json", v3 / "holdout.json", ROOT / "data" / "trial" / "writer_test" / "repos.json"):
        data = json.loads(f.read_text(encoding="utf-8"))
        rows = data if isinstance(data, list) else data.get("repos", data)
        for r in rows:
            names.add((r["full_name"] if isinstance(r, dict) else str(r)).lower())
    return names


def cmd_sample() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    dest = OUT / "sample.json"
    if dest.exists():
        print(f"{dest.name} exists; kept")
        return
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    taken = taken_names()
    rows = []
    for src in ("census-trial", "sampler"):
        ids = con.execute(
            "select id, full_name from repos where source = ? and trim(coalesce(readme, '')) <> '' "
            "and coalesce(status, '') <> 'NOTHING_TO_READ' and coalesce(classified_by, '') not like 'gemini:%' "
            "order by id", (src,)).fetchall()
        pool = [i for i, n in ids if n.lower() not in taken]
        chosen = random.Random(f"{SEED}-{src}").sample(pool, PER_SOURCE)
        for k, rid in enumerate(sorted(chosen), 1):
            r = con.execute("select full_name, description, language, topics, readme, summary, file_tree, deps, "
                            "homepage, status, classified_by from repos where id = ?", (rid,)).fetchone()
            full, desc, lang, topics, readme, summary, tree, deps, homepage, status, by = r
            try:
                t = json.loads(topics) if topics else []
            except ValueError:
                t = []
            bolt = (summary or "").strip() if (by or "").startswith(("local:", "nim:")) else ""
            rows.append({"id": f"{'c' if src == 'census-trial' else 's'}{k:02d}", "repo_id": rid, "source": src,
                         "full_name": full, "description": desc or "", "language": lang or "",
                         "topics": [str(x) for x in t] if isinstance(t, list) else [], "readme": readme or "",
                         "bolt": bolt, "file_tree": tree or "", "deps": deps or "", "homepage": homepage or "",
                         "db_status": status, "db_classified_by": by})
        print(f"{src}: 50 of {len(pool)} eligible")
    dest.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"wrote {len(rows)} rows; overlap with v2 and v3: {len(taken & {r['full_name'].lower() for r in rows})}")


def load_sample() -> list[dict]:
    return json.loads((OUT / "sample.json").read_text(encoding="utf-8"))


def cmd_write(model: str) -> None:
    fz = frozen()
    repos = load_sample()
    path = OUT / f"D2_{model}.jsonl"
    done = set()
    if path.exists():
        done = {json.loads(x)["full_name"] for x in path.read_text(encoding="utf-8").splitlines() if x.strip()}
    todo = [r for r in repos if r["full_name"] not in done]
    if not todo:
        print(f"{path.name}: all done")
        return
    proc = fz.start_server(model, OUT / f"server_D2_{model}.log")
    errors = 0
    try:
        with path.open("a", encoding="utf-8") as fh:
            for i, r in enumerate(todo, 1):
                c = fz.Caller(model)
                try:
                    rec = fz.pipeline(c, r, "D2")
                    errors = 0
                except (urllib.error.URLError, OSError, TimeoutError, KeyError, ValueError) as exc:
                    errors += 1
                    print(f"{r['id']}: failed ({exc})", flush=True)
                    with (OUT / f"errors_D2_{model}.txt").open("a", encoding="utf-8") as ef:
                        ef.write(f"{r['full_name']}\t{exc}\n")
                    if errors >= 3:
                        print("3 failures in a row; stopping", flush=True)
                        return
                    continue
                rec.update({"id": r["id"], "source_set": r["source"], "variant": "D2", "model": model,
                            "prompt_tokens": c.prompt_tokens, "gen_tokens": c.gen_tokens,
                            "code": fz.code_checks(rec["sentence"], r)})
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                fh.flush()
                print(f"[{i}/{len(todo)}] {rec['wall_s']:5.1f} s {rec['calls']} calls {r['id']}", flush=True)
    finally:
        fz.stop_server(proc) if hasattr(fz, "stop_server") else fz.w.stop_server(proc)


def cmd_judge(limit: int) -> None:
    import gemini_judge as gj
    from necromancer.agents.archivist import Archivist
    from necromancer.agents.providers import Env
    from necromancer.db.models import Repo
    from sqlalchemy import select

    key = Env().get("GEMINI_API_KEY")
    if not key:
        print("no GEMINI_API_KEY in the project settings")
        return
    log = OUT / "gemini.jsonl"
    done = set()
    sent = 0
    if log.exists():
        for x in log.read_text(encoding="utf-8").splitlines():
            if x.strip():
                row = json.loads(x)
                sent += row.get("requests", 1)
                if row.get("http") == 200:
                    done.add(row["full_name"])
    quota = gj.Quota(gj.OUT / "quota.json", gj.DAILY_CAP)
    factory = gj.ro_factory()
    archivist = Archivist(provider=None)
    last = 0.0
    for r in load_sample():
        if r["full_name"] in done:
            continue
        if sent >= min(limit, GEMINI_MAX):
            print(f"request cap reached ({sent})")
            break
        with factory() as s:
            repo = s.execute(select(Repo).where(Repo.id == r["repo_id"])).scalar_one()
            text = gj.prompt_text(archivist, repo)
            flag = gj.rules_flag_for(repo)
        row = {"id": r["id"], "full_name": r["full_name"], "source": r["source"], "requests": 0}
        for attempt in range(6):
            wait = GEMINI_GAP_S - (time.time() - last)
            if wait > 0:
                time.sleep(wait)
            if quota.left() <= 0 or sent >= GEMINI_MAX:
                break
            last = time.time()
            quota.spend()
            sent += 1
            row["requests"] += 1
            code, data = gj.ask(key, text)
            row["http"] = code
            if code == 200:
                break
            kind = gj.failure_kind(code, data)
            row["error"] = gj.error_text(data)[:300]
            if kind != "retry":
                break
            pause = min(300, 60 * 2 ** attempt)
            print(f"{r['id']}: HTTP {code}; waiting {pause}s", flush=True)
            time.sleep(pause)
        if row.get("http") == 200:
            status_p, kind_p = gj.parse_answers(data)
            row |= {"status_p": status_p, "kind_p": kind_p, "rules_flag": flag,
                    "tokens": (data.get("usage") or {}).get("total_input_tokens")}
            try:
                d = gj.decide(status_p, kind_p, flag)
                row |= {"p_eligible": round(d.p_eligible, 4), "verdict": d.verdict, "final": d.status.value}
                row.pop("error", None)
            except ValueError as exc:
                row["error"] = str(exc)
        with log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"{r['id']} http {row.get('http')} {row.get('verdict', 'no verdict')}  sent {sent}", flush=True)
        if row.get("http") in (401, 403, 404):
            print("refused; stopping")
            break
    print(f"done; {sent} requests in all")


def cmd_blind() -> None:
    fz = frozen()
    repos = {r["full_name"]: r for r in load_sample()}
    recs = {}
    for m in ("e2b_q4", "e4b_q4"):
        recs[m] = {json.loads(x)["full_name"]: json.loads(x)
                   for x in (OUT / f"D2_{m}.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()}
    rng = random.Random(SEED + 7)
    key, lines = {}, []
    for r in load_sample():
        a, b = recs["e2b_q4"].get(r["full_name"]), recs["e4b_q4"].get(r["full_name"])
        if not a or not b:
            continue
        pair = [("e2b_q4", a["sentence"]), ("e4b_q4", b["sentence"])]
        rng.shuffle(pair)
        key[r["id"]] = {"A": pair[0][0], "B": pair[1][0], "full_name": r["full_name"]}
        lines.append({"id": r["id"], "full_name": r["full_name"], "language": r["language"],
                      "github_description": r["description"], "readme_excerpt": fz.clean_readme(r["readme"], 4000),
                      "A": pair[0][1], "B": pair[1][1]})
    with (OUT / "blind.jsonl").open("w", encoding="utf-8") as fh:
        for x in lines:
            fh.write(json.dumps(x, ensure_ascii=False) + "\n")
    (OUT / "blind_key.json").write_text(json.dumps(key, indent=1), encoding="utf-8")
    print(f"wrote {len(lines)} rows to blind.jsonl and the key to blind_key.json")


def cmd_stats() -> None:
    sample = load_sample()
    res = {}
    for m in ("e2b_q4", "e4b_q4"):
        p = OUT / f"D2_{m}.jsonl"
        if not p.exists():
            continue
        rows = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
        for src in ("census-trial", "sampler", "all"):
            g = [x for x in rows if src == "all" or x["source_set"] == src]
            if not g:
                continue
            s = {"n": len(g), "s_mean": round(statistics.mean(x["wall_s"] for x in g), 1),
                 "s_median": round(statistics.median(x["wall_s"] for x in g), 1),
                 "calls": round(statistics.mean(x["calls"] for x in g), 1),
                 "rewrites": sum(1 for x in g if len({y["round"] for y in x["rounds"]}) > 1),
                 "fallbacks": sum(1 for x in g if x["source"].startswith("fallback")),
                 "soft": sum(1 for x in g if x["source"].startswith("model, soft")),
                 "rule_clean": sum(1 for x in g if not x["code"])}
            res[f"{m}/{src}"] = s
            print(f"{m:7} {src:13} " + "  ".join(f"{k} {v}" for k, v in s.items()))
    gl = OUT / "gemini.jsonl"
    if gl.exists():
        rows = [json.loads(x) for x in gl.read_text(encoding="utf-8").splitlines() if x.strip()]
        for src in ("census-trial", "sampler"):
            g = [x for x in rows if x["source"] == src]
            v = {k: sum(1 for x in g if x.get("verdict") == k) for k in ("show", "hold", "hide")}
            v["errors"] = sum(1 for x in g if "verdict" not in x)
            res[f"gemini/{src}"] = v
            print(f"gemini  {src:13} " + "  ".join(f"{k} {n}" for k, n in v.items()))
        res["gemini/requests"] = sum(x.get("requests", 1) for x in rows)
        print("gemini requests", res["gemini/requests"])
    (OUT / "stats.json").write_text(json.dumps(res, indent=1), encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("sample")
    p = sub.add_parser("write")
    p.add_argument("--model", required=True, choices=["e2b_q4", "e4b_q4"])
    p = sub.add_parser("judge")
    p.add_argument("--limit", type=int, default=GEMINI_MAX)
    sub.add_parser("blind")
    sub.add_parser("stats")
    a = ap.parse_args()
    if a.cmd == "sample":
        cmd_sample()
    elif a.cmd == "write":
        cmd_write(a.model)
    elif a.cmd == "judge":
        cmd_judge(a.limit)
    elif a.cmd == "blind":
        cmd_blind()
    else:
        cmd_stats()


if __name__ == "__main__":
    main()
