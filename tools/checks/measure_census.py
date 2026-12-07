"""Plan v4, steps M2 and M3: what a census sieve would remove, and how good the census is.

    python tools/checks/measure_census.py sample            # random public repos from GitHub
    python tools/checks/measure_census.py github            # GitHub's own facts for them (GraphQL)
    python tools/checks/measure_census.py eco               # the same repos, and the pool, in ecosyste.ms
    python tools/checks/measure_census.py report

sample: picks random repo ids up to GitHub's newest and reads one page of
public repos after each (GET /repositories?since=). A page after a random
point over-represents sparse id ranges, so every repo is weighted by the
density of its page (repos per id) in the report.

github: one GraphQL query per 40 repos for the facts the sieve rules need
(fork, mirror, archived, empty, disabled, size, stars, last push, root
files for the README, description, topics).

eco: looks each sampled repo, and each repo in the pool, up in ecosyste.ms
(repos.ecosyste.ms, 5,000 calls an hour per address), paced below that.

Every step resumes. Output: data/census_probe/. The database is opened read
only. Tokens and keys are never printed or written.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import re
import sqlite3
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

OUT = ROOT / "data" / "census_probe"
DB_PATH = ROOT / "data" / "necromancer.db"
SEED = 20261206
ECO_BASE = "https://repos.ecosyste.ms/api/v1/hosts/GitHub/repositories/"
ECO_UA = "necromancer-research/0.1"
GITHUB_PUBLIC = 395_000_000   # Octoverse 2025, public repositories
ECO_GITHUB = 355_588_341      # ecosyste.ms hosts/GitHub, 2026-12-06
README_RE = re.compile(r"^readme(\..*)?$", re.I)
TEXT_FREE_SKIP = {"nothing_to_read", "bulk_store"}   # these two kind rules need README text

GQL = """query($ids: [ID!]!) {
  rateLimit { cost remaining resetAt }
  nodes(ids: $ids) {
    ... on Repository {
      id databaseId nameWithOwner isFork isMirror isArchived isTemplate isEmpty isDisabled isLocked
      diskUsage stargazerCount forkCount pushedAt createdAt description
      primaryLanguage { name }
      repositoryTopics(first: 10) { nodes { topic { name } } }
      object(expression: "HEAD:") { ... on Tree { entries { name type } } }
    }
  }
}"""


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------

def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass
    return rows


def append_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


def db_rows(sql: str) -> list[tuple]:
    con = sqlite3.connect(f"file:{DB_PATH.as_posix()}?mode=ro", uri=True)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def parse_time(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00").replace(" ", "T")).astimezone(timezone.utc)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# sample
# ---------------------------------------------------------------------------

async def sample_cmd(args) -> int:
    from necromancer.github.client import GitHubClient

    gh = GitHubClient()
    pages_path, sample_path, run_path = OUT / "pages.jsonl", OUT / "sample.jsonl", OUT / "run.json"
    try:
        run = json.loads(run_path.read_text(encoding="utf-8")) if run_path.exists() else {}
        if not run.get("max_id"):
            lo = int(db_rows("select max(github_id) from repos")[0][0] or 1)
            hi = 4_000_000_000
            probes = 0
            while hi - lo > 100_000:
                mid = (lo + hi) // 2
                items = (await gh.request("GET", "/repositories", params={"since": mid})).json()
                probes += 1
                lo, hi = (mid, hi) if items else (lo, mid)
            run = {"seed": args.seed, "pages": args.pages, "max_id": lo, "max_id_probes": probes,
                   "started": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            run_path.parent.mkdir(parents=True, exist_ok=True)
            run_path.write_text(json.dumps(run, indent=1), encoding="utf-8")
            print(f"newest public repo id is about {lo:,} ({probes} probes)")
        rng = random.Random(run["seed"])
        starts = [rng.randint(1, run["max_id"]) for _ in range(run["pages"])]
        done = {p["since"] for p in read_jsonl(pages_path)}
        for i, since in enumerate(starts):
            if since in done:
                continue
            items = (await gh.request("GET", "/repositories", params={"since": since})).json()
            ids = [it["id"] for it in items]
            append_jsonl(sample_path, [{
                "github_id": it["id"], "node_id": it.get("node_id"), "full_name": it.get("full_name"),
                "fork": bool(it.get("fork")), "owner_type": (it.get("owner") or {}).get("type"),
                "since": since, "page": i,
            } for it in items])
            append_jsonl(pages_path, [{"page": i, "since": since, "n": len(items),
                                       "first_id": min(ids) if ids else None, "last_id": max(ids) if ids else None}])
            if (i + 1) % 10 == 0:
                print(f"page {i + 1}/{len(starts)}", flush=True)
        print(f"sample: {len(read_jsonl(sample_path)):,} repos on {len(read_jsonl(pages_path))} pages")
    finally:
        await gh.close()
    return 0


# ---------------------------------------------------------------------------
# github
# ---------------------------------------------------------------------------

def facts_from_node(node: dict) -> dict:
    tree = node.get("object") or {}
    entries = tree.get("entries") if isinstance(tree, dict) else None
    readme = next((e["name"] for e in (entries or []) if README_RE.match(e.get("name") or "")
                   and e.get("type") == "blob"), None)
    topics = [((n or {}).get("topic") or {}).get("name") for n in ((node.get("repositoryTopics") or {}).get("nodes") or [])]
    return {
        "node_id": node.get("id"), "github_id": node.get("databaseId"), "full_name": node.get("nameWithOwner"),
        "found": True, "fork": node.get("isFork"), "mirror": node.get("isMirror"), "archived": node.get("isArchived"),
        "template": node.get("isTemplate"), "empty": node.get("isEmpty"), "disabled": node.get("isDisabled"),
        "locked": node.get("isLocked"), "size_kb": node.get("diskUsage"), "stars": node.get("stargazerCount"),
        "forks": node.get("forkCount"), "pushed_at": node.get("pushedAt"), "created_at": node.get("createdAt"),
        "description": node.get("description"), "language": (node.get("primaryLanguage") or {}).get("name"),
        "topics": [t for t in topics if t], "root_entries": len(entries) if entries is not None else None,
        "readme": readme,
    }


async def github_cmd(args) -> int:
    from necromancer.github.graphql_client import GraphQLClient

    sample = read_jsonl(OUT / "sample.jsonl")
    done = {r["node_id"] for r in read_jsonl(OUT / "github.jsonl")}
    todo = [r["node_id"] for r in sample if r.get("node_id") and r["node_id"] not in done]
    todo = list(dict.fromkeys(todo))
    print(f"{len(todo):,} repos to look up on GitHub, {args.batch} a query")
    from necromancer.github.graphql_client import GraphQLError

    gql = GraphQLClient(min_interval=1.0)
    points = 0

    async def look_up(ids: list[str], tries: int = 0) -> list[dict]:
        """One query; on a GitHub timeout (502/503/504) split the batch, as the client advises."""
        nonlocal points
        try:
            body = await gql.query(GQL, {"ids": ids})
        except GraphQLError as exc:
            if len(ids) > 1:
                half = len(ids) // 2
                return await look_up(ids[:half]) + await look_up(ids[half:])
            if tries < 2:
                await asyncio.sleep(10 * (tries + 1))
                return await look_up(ids, tries + 1)
            return [{"node_id": ids[0], "found": None, "problem": str(exc)}]
        points += gql.last_cost or 0
        nodes = ((body.get("data") or {}).get("nodes")) or [None] * len(ids)
        return [facts_from_node(node) if node else {"node_id": nid, "found": False} for nid, node in zip(ids, nodes)]

    try:
        for i in range(0, len(todo), args.batch):
            ids = todo[i:i + args.batch]
            append_jsonl(OUT / "github.jsonl", await look_up(ids))
            if (i // args.batch) % 25 == 0:
                print(f"  {i + len(ids):,}/{len(todo):,}  points so far {points}, left {gql.remaining}", flush=True)
    finally:
        await gql.close()
    print(f"github: done, {points} points")
    return 0


# ---------------------------------------------------------------------------
# eco
# ---------------------------------------------------------------------------

def eco_fields(data: dict) -> dict:
    meta = data.get("metadata") or {}
    files = meta.get("files") if isinstance(meta, dict) else None
    return {
        "fork": data.get("fork"), "archived": data.get("archived"), "template": data.get("template"),
        "mirror": bool(data.get("mirror_url")), "size_kb": data.get("size"), "stars": data.get("stargazers_count"),
        "pushed_at": data.get("pushed_at"), "created_at": data.get("created_at"),
        "last_synced_at": data.get("last_synced_at"), "language": data.get("language"),
        "description": data.get("description"), "topics": data.get("topics") or [],
        "readme": (files or {}).get("readme") if isinstance(files, dict) else None,
        "has_files_meta": isinstance(files, dict), "status": data.get("status"), "tags_count": data.get("tags_count"),
    }


async def eco_cmd(args) -> int:
    import httpx

    targets = [("sample", r["full_name"]) for r in read_jsonl(OUT / "sample.jsonl") if r.get("full_name")]
    targets += [("pool", name) for (name,) in db_rows("select full_name from repos order by id")]
    done = {(r["set"], r["full_name"]) for r in read_jsonl(OUT / "eco.jsonl")}
    todo = [t for t in dict.fromkeys(targets) if t not in done]
    print(f"{len(todo):,} lookups to make in ecosyste.ms, at most {args.per_hour:,} an hour")
    gap = 3600.0 / args.per_hour
    queue: asyncio.Queue = asyncio.Queue()
    for t in todo:
        queue.put_nowait(t)
    state = {"next_slot": time.monotonic(), "done": 0, "lock": asyncio.Lock(), "wait_until": 0.0}

    async def worker(client):
        while not queue.empty():
            which, name = queue.get_nowait()
            async with state["lock"]:
                now = time.monotonic()
                slot = max(state["next_slot"], now, state["wait_until"])
                state["next_slot"] = slot + gap
            await asyncio.sleep(max(slot - time.monotonic(), 0))
            row = {"set": which, "full_name": name}
            started = time.monotonic()
            for attempt in range(5):
                try:
                    resp = await client.get(ECO_BASE + quote(name, safe=""))
                except Exception as exc:  # noqa: BLE001
                    row.update(http=None, problem=type(exc).__name__)
                    await asyncio.sleep(5 * (attempt + 1))
                    continue
                if resp.status_code == 429:
                    reset = resp.headers.get("x-ratelimit-reset")
                    pause = max(float(reset) - time.time(), 30) if reset and reset.isdigit() else 120
                    state["wait_until"] = time.monotonic() + pause
                    print(f"  ecosyste.ms said 429; pausing {pause:.0f}s", flush=True)
                    await asyncio.sleep(pause)
                    continue
                row["http"] = resp.status_code
                row.pop("problem", None)
                if resp.status_code == 200:
                    row.update(eco_fields(resp.json()))
                remaining = resp.headers.get("x-ratelimit-remaining")
                if remaining and remaining.isdigit() and int(remaining) < 25:
                    reset = resp.headers.get("x-ratelimit-reset")
                    if reset and reset.isdigit():
                        state["wait_until"] = time.monotonic() + max(float(reset) - time.time(), 0) + 5
                break
            row["seconds"] = round(time.monotonic() - started, 2)
            append_jsonl(OUT / "eco.jsonl", [row])
            state["done"] += 1
            if state["done"] % 500 == 0:
                print(f"  {state['done']:,}/{len(todo):,}", flush=True)

    async with httpx.AsyncClient(timeout=30.0, headers={"User-Agent": ECO_UA}) as client:
        await asyncio.gather(*(worker(client) for _ in range(args.workers)))
    print("eco: done")
    return 0


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------

def kind_text_free(full_name, description, topics, size_kb) -> str | None:
    from necromancer.utils.repo_kind import find_kind

    f = find_kind(full_name, description, topics, None, size_kb)
    return f.kind if f and f.kind not in TEXT_FREE_SKIP else None


def sieve_rules(facts: dict, source: str) -> list[tuple[str, bool]]:
    """(rule, removes?) in funnel order, from GitHub facts or ecosyste.ms fields."""
    size = facts.get("size_kb")
    if source == "github":
        empty = bool(facts.get("empty")) or size == 0
        no_readme = facts.get("readme") is None and facts.get("root_entries") is not None
        gone = bool(facts.get("disabled")) or bool(facts.get("locked"))
    else:
        empty = size == 0
        no_readme = facts.get("has_files_meta") and facts.get("readme") is None
        gone = False
    return [
        ("fork", bool(facts.get("fork"))),
        ("mirror", bool(facts.get("mirror"))),
        ("archived", bool(facts.get("archived"))),
        ("disabled or locked", gone),
        ("empty (size 0)", empty),
        ("no README file", bool(no_readme)),
        ("kind rule (no README needed)",
         kind_text_free(facts.get("full_name"), facts.get("description"), facts.get("topics"), size) is not None),
    ]


def weighted_share(pairs: list[tuple[float, bool]]) -> float:
    tot = sum(w for w, _ in pairs)
    return sum(w for w, hit in pairs if hit) / tot if tot else float("nan")


def pct(x: float) -> str:
    return "-" if x != x else f"{100 * x:.1f}%"


def report_cmd(args) -> int:
    pages = {p["page"]: p for p in read_jsonl(OUT / "pages.jsonl")}
    sample = read_jsonl(OUT / "sample.jsonl")
    gh = {r["node_id"]: r for r in read_jsonl(OUT / "github.jsonl")}
    eco_rows = read_jsonl(OUT / "eco.jsonl")
    eco_s = {r["full_name"].lower(): r for r in eco_rows if r["set"] == "sample" and "http" in r}
    eco_p = {r["full_name"].lower(): r for r in eco_rows if r["set"] == "pool" and "http" in r}
    out: dict = {"generated": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    lines: list[str] = []
    say = lines.append

    def weight(row) -> float:
        p = pages.get(row["page"]) or {}
        span = (p.get("last_id") or 0) - (p.get("since") or 0)
        return (p.get("n") or 0) / span if span > 0 else 0.0

    run = json.loads((OUT / "run.json").read_text(encoding="utf-8")) if (OUT / "run.json").exists() else {}
    densities = [p["n"] / (p["last_id"] - p["since"]) for p in pages.values() if p.get("last_id") and p["last_id"] > p["since"]]
    n_list = (run.get("max_id") or 0) * (statistics.mean(densities) if densities else 0)
    if n_list:
        say(f"GitHub's public list holds about {n_list / 1e6:,.0f}M repos "
            f"(newest id {run['max_id']:,} times {statistics.mean(densities):.4f} repos per id).")
        out["github_list_estimate"] = n_list
    found = [(s, gh[s["node_id"]]) for s in sample if s.get("node_id") in gh and gh[s["node_id"]].get("found")]
    gone = sum(1 for s in sample if s.get("node_id") in gh and gh[s["node_id"]].get("found") is False)
    say(f"Sample: {len(sample):,} public repos on {len(pages)} random pages; GitHub facts for {len(found):,} "
        f"({gone} gone since listed).")
    ws = [weight(s) for s, _ in found]
    if ws:
        say(f"  page weights (repos per id): median {statistics.median(ws):.3f}, "
            f"min {min(ws):.3f}, max {max(ws):.3f}")

    # M2: the funnel on GitHub's own facts.
    if found:
        say("")
        say("M2. What each sieve rule removes (GitHub's own facts, weighted)")
        say(f"  {'rule':32} {'alone':>8} {'left after':>11} {'repos left':>16}")
        alive = [(weight(s), f) for s, f in found]
        rules = [name for name, _ in sieve_rules(found[0][1], "github")]
        out["m2"] = []
        for idx, name in enumerate(rules):
            alone = weighted_share([(w, sieve_rules(f, "github")[idx][1]) for w, f in [(weight(s), f) for s, f in found]])
            alive = [(w, f) for w, f in alive if not sieve_rules(f, "github")[idx][1]]
            left = sum(w for w, _ in alive) / sum(weight(s) for s, _ in found)
            say(f"  {name:32} {pct(alone):>8} {pct(left):>11} {left * n_list / 1e6:>13,.1f}M")
            out["m2"].append({"rule": name, "alone": alone, "left": left, "repos_left": left * n_list})
        stars0 = weighted_share([(weight(s), (f.get("stars") or 0) == 0) for s, f in found])
        say(f"  (not a rule) no stars at all: {pct(stars0)} of public repos")
        out["stars0"] = stars0

        # Candidate rules, not adopted: how much more each would take from the survivors.
        def one_day(f):
            c, p = parse_time(f.get("created_at")), parse_time(f.get("pushed_at"))
            return bool(c and p and (p - c).total_seconds() < 86400)

        candidates = [
            ("last push within a day of creation", one_day),
            ("under 50 KB", lambda f: (f.get("size_kb") or 0) < 50),
            ("no description and no topics", lambda f: not (f.get("description") or "").strip() and not f.get("topics")),
        ]
        surv = [(weight(s), f) for s, f in found if not any(hit for _, hit in sieve_rules(f, "github"))]
        surv_w = sum(w for w, _ in surv)
        say("  Candidate rules, not adopted, applied to the survivors only:")
        out["m2_candidates"] = []
        for label, test in candidates:
            share = weighted_share([(w, test(f)) for w, f in surv])
            say(f"    {label:38} would remove {pct(share):>6} of survivors ({share * surv_w / sum(weight(s) for s, _ in found) * n_list / 1e6:,.1f}M)")
            out["m2_candidates"].append({"rule": label, "share_of_survivors": share})
        all3 = weighted_share([(w, all(t(f) for _, t in candidates)) for w, f in surv])
        say(f"    {'all three at once':38} would remove {pct(all3):>6} of survivors")
        unweighted_left = sum(1 for _, f in found if not any(hit for _, hit in sieve_rules(f, "github"))) / len(found)
        say(f"  unweighted, for comparison: {pct(unweighted_left)} left after every rule")

    # M3a: coverage of random public repos in ecosyste.ms.
    if found and eco_s:
        say("")
        say("M3. ecosyste.ms against GitHub, on the random sample")
        looked = [(s, f) for s, f in found if (f.get("full_name") or s["full_name"]).lower() in eco_s
                  or s["full_name"].lower() in eco_s]

        def eco_for(s, f):
            return eco_s.get((f.get("full_name") or "").lower()) or eco_s.get(s["full_name"].lower())

        have = [(s, f, eco_for(s, f)) for s, f in looked if eco_for(s, f) and eco_for(s, f).get("http") == 200]
        cov = weighted_share([(weight(s), bool(eco_for(s, f)) and eco_for(s, f).get("http") == 200) for s, f in looked])
        survivors = [(s, f) for s, f in looked if not any(hit for _, hit in sieve_rules(f, "github"))]
        cov_surv = weighted_share([(weight(s), eco_for(s, f).get("http") == 200) for s, f in survivors])
        say(f"  looked up {len(looked):,}; ecosyste.ms knows {pct(cov)} of random public repos, "
            f"{pct(cov_surv)} of those that pass the sieve")
        out["m3_coverage"] = cov
        out["m3_coverage_survivors"] = cov_surv
        if have:
            say(f"  {'rule':32} {'GitHub says':>12} {'eco says':>10} {'agree':>7}")
            for idx in range(len(sieve_rules(have[0][1], "github"))):
                name = sieve_rules(have[0][1], "github")[idx][0]
                g = [sieve_rules(f, "github")[idx][1] for _, f, _ in have]
                e = [sieve_rules({**er, "full_name": f.get("full_name")}, "eco")[idx][1] for _, f, er in have]
                agree = sum(1 for a, b in zip(g, e) if a == b) / len(have)
                say(f"  {name:32} {pct(sum(g) / len(have)):>12} {pct(sum(e) / len(have)):>10} {pct(agree):>7}")
            now = datetime.now(timezone.utc)
            sync_age = [(now - t).days for _, _, er in have if (t := parse_time(er.get("last_synced_at")))]
            if sync_age:
                say(f"  days since ecosyste.ms last synced the repo: median {statistics.median(sync_age):.0f}, "
                    f"90th percentile {sorted(sync_age)[int(0.9 * (len(sync_age) - 1))]}")
                out["m3_sync_age_median_days"] = statistics.median(sync_age)
            lag = [((parse_time(f.get("pushed_at")) - parse_time(er.get("pushed_at"))).total_seconds() / 86400)
                   for _, f, er in have if parse_time(f.get("pushed_at")) and parse_time(er.get("pushed_at"))]
            if lag:
                same = sum(1 for d in lag if abs(d) < 1) / len(lag)
                say(f"  last push: same day as GitHub for {pct(same)}; median lag {statistics.median(lag):.1f} days")

    # M3b: the pool, against fresh GitHub numbers in the database.
    if eco_p:
        say("")
        say("M3. ecosyste.ms against the pool (5,840 repos refreshed from GitHub today)")
        pool = {r[0].lower(): r for r in db_rows("select full_name, stars, pushed_at, archived from repos")}
        hit = [(pool[n], e) for n, e in eco_p.items() if n in pool]
        have = [(p, e) for p, e in hit if e.get("http") == 200]
        say(f"  looked up {len(hit):,}; found {len(have):,} ({pct(len(have) / len(hit) if hit else float('nan'))})")
        if have:
            diffs = [abs((e.get("stars") or 0) - (p[1] or 0)) for p, e in have]
            close = sum(1 for (p, e) in have if abs((e.get("stars") or 0) - (p[1] or 0)) <= max(2, 0.1 * (p[1] or 0)))
            say(f"  stars: median gap {statistics.median(diffs):.0f}; within 10% (or 2) for {pct(close / len(have))}")
            lag = [((parse_time(p[2]) - parse_time(e.get("pushed_at"))).total_seconds() / 86400)
                   for p, e in have if parse_time(p[2]) and parse_time(e.get("pushed_at"))]
            if lag:
                say(f"  last push: median lag {statistics.median(lag):.1f} days, "
                    f"90th percentile {sorted(lag)[int(0.9 * (len(lag) - 1))]:.1f}")
            arch = sum(1 for p, e in have if bool(p[3]) != bool(e.get("archived")))
            say(f"  archived flag disagrees for {arch} repos")
            out["m3_pool"] = {"looked": len(hit), "found": len(have), "stars_close": close / len(have)}

    text = "\n".join(lines)
    print(text)
    (OUT / "report.txt").write_text(text + "\n", encoding="utf-8")
    (OUT / "report.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sample")
    s.add_argument("--pages", type=int, default=100)
    s.add_argument("--seed", type=int, default=SEED)
    g = sub.add_parser("github")
    g.add_argument("--batch", type=int, default=40)
    e = sub.add_parser("eco")
    e.add_argument("--per-hour", type=int, default=4000)
    e.add_argument("--workers", type=int, default=3)
    sub.add_parser("report")
    args = ap.parse_args()
    if args.cmd == "report":
        return report_cmd(args)
    return asyncio.run({"sample": sample_cmd, "github": github_cmd, "eco": eco_cmd}[args.cmd](args))


if __name__ == "__main__":
    sys.exit(main())
