"""
Archivist Benchmark Harness — deterministic, human-auditable.
No batching tricks, no silent caching, no dropped failures.
Run once per provider. Compare the output files by eye.

Ground truth is a hand-labelled set (tests/fixtures/eval_repos.json), drawn
label-blind from the trawled corpus + a stale-repo stratum and labelled by a human.

Caching covers INPUTS ONLY: the GraphQL payload is snapshotted to
data/eval_cache/eval_repos_snapshot.json so every run scores the same bytes.
Predictions are never cached. Use --refresh to re-fetch inputs.

Usage: python archivist_benchmark.py --provider groq --model gpt-oss-120b
"""
import asyncio
import json
import time
import csv
import argparse
from pathlib import Path
from datetime import datetime, timezone

EVAL_SET = Path("tests/fixtures/eval_repos.json")
OUT_DIR = Path("benchmark_results")
OUT_DIR.mkdir(exist_ok=True)

# Snapshot of the GraphQL payload so runs are reproducible: same inputs every time,
# 0 points after the first fetch. --refresh forces a re-fetch.
CACHE_PATH = Path("data/eval_cache/eval_repos_snapshot.json")

ELIGIBLE = {"COMPLETE", "MAINTAINED"}
INELIGIBLE = {"ABANDONED", "DEAD", "GENERATED"}
CLASSES = ["COMPLETE", "MAINTAINED", "ABANDONED", "DEAD", "GENERATED"]


def to_binary(label):
    if label in ELIGIBLE: return "ELIGIBLE"
    if label in INELIGIBLE: return "INELIGIBLE"
    return "FAIL"


def load_eval_items():
    return json.loads(EVAL_SET.read_text())


async def fetch_repos(items: list[dict]) -> dict:
    """Fetch eval repos via GraphQL (1 point each) + 1 REST call each for size.

    Returns {full_name: fields}. Both calls are recorded in the input snapshot,
    so they happen once per cache refresh, not per benchmark run.
    """
    from necromancer.github.client import GitHubClient
    from necromancer.github.graphql_client import GraphQLClient
    from necromancer.utils.deps import parse_dependencies

    client = GraphQLClient()
    rest = GitHubClient()
    fetched = {}
    try:
        for item in items:
            full_name = item["full_name"]
            owner, name = full_name.split("/")
            langs = [item["language"]] if item.get("language") else None
            gql_result = await client.fetch_repo(owner, name, langs)
            if not gql_result:
                continue

            deps = {}
            if gql_result.get("deps"):
                raw_deps = json.loads(gql_result["deps"])
                for fname, content in raw_deps.items():
                    if content:
                        parsed = parse_dependencies(fname, content)
                        if parsed:
                            deps[fname] = parsed

            # GraphQL has no repo size; one REST GET supplies it (free quota).
            try:
                size_kb = (await rest.get_repo(owner, name)).get("size")
            except Exception as e:
                print(f"  [warn] size lookup failed for {full_name}: {e}")
                size_kb = None

            fetched[full_name] = {
                "description": gql_result.get("description") or item.get("description"),
                "stars": gql_result.get("stars", 0),
                "language": gql_result.get("language") or item.get("language"),
                "topics": json.dumps(gql_result.get("topics") or []),
                "pushed_at": gql_result.get("pushed_at"),
                "created_at": gql_result.get("created_at"),
                "license": gql_result.get("license"),
                "size_kb": size_kb,
                "default_branch": gql_result.get("default_branch"),
                "archived": gql_result.get("archived", False),
                "readme": gql_result.get("readme"),
                "file_tree": gql_result.get("file_tree"),
                "deps": json.dumps(deps) if deps else None,
            }
            print(f"  fetched {full_name}")
    finally:
        await client.close()
        await rest.close()
    return fetched


async def load_or_fetch(eval_items: list[dict], refresh: bool = False) -> dict:
    """Load the snapshot, fetch only what is missing, then rewrite the snapshot."""
    required = {i["full_name"] for i in eval_items}
    cached: dict = {}
    fetched_at = None

    if not refresh and CACHE_PATH.exists():
        try:
            blob = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
            fetched_at = blob.get("fetched_at")
            cached = {k: v for k, v in blob.get("repos", {}).items() if k in required}
        except Exception as e:
            print(f"Snapshot unreadable ({e}); refetching everything.")

    missing = [i for i in eval_items if i["full_name"] not in cached]
    print(f"Snapshot: {len(cached)} cached, {len(missing)} to fetch (fetched_at={fetched_at})")

    if missing:
        fetched = await fetch_repos(missing)
        cached.update(fetched)
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        CACHE_PATH.write_text(
            json.dumps(
                {
                    "fetched_at": datetime.now(timezone.utc).isoformat(),
                    "repos": cached,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"Snapshot written: {CACHE_PATH} ({len(cached)} repos)")

    return cached


async def run_benchmark(provider, model, pace_seconds, refresh=False):
    eval_items = load_eval_items()
    run_id = f"{provider}_{model}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"
    log_path = OUT_DIR / f"{run_id}.csv"

    from necromancer.agents.archivist import get_archivist

    repos_data = await load_or_fetch(eval_items, refresh=refresh)
    unfetched = [i["full_name"] for i in eval_items if i["full_name"] not in repos_data]
    if unfetched:
        print(f"[warn] {len(unfetched)} repos have no data (will score as FAIL): {unfetched}")

    print(f"Loaded {len(repos_data)} repos, starting classification...")
    
    archivist = await get_archivist(provider)

    rows = []
    with open(log_path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["repo", "expected", "predicted", "predicted_binary", "expected_binary",
                          "correct_binary", "correct_5way", "latency_s", "error"])

        for i, item in enumerate(eval_items, 1):
            name, expected = item["full_name"], item["expected"]
            
            if name not in repos_data:
                # Fetch failed - count as FAIL
                pred_bin, exp_bin = "FAIL", to_binary(expected)
                row = [name, expected, "FAIL", pred_bin, exp_bin, pred_bin == exp_bin, False, 0, "fetch_failed"]
                writer.writerow(row)
                rows.append(row)
                print(f"[{i}/{len(eval_items)}] {name}: fetch failed")
                time.sleep(pace_seconds)
                continue

            t0 = time.monotonic()
            error = ""
            predicted = "FAIL"
            
            try:
                from necromancer.db.models import Repo, RepoStatus
                repo_data = repos_data[name]
                repo = Repo(
                    github_id=0,
                    full_name=name,
                    **repo_data,
                    status=RepoStatus.UNKNOWN,
                )
                result = await archivist.classify(repo)
                predicted = result.status.value
            except Exception as e:
                error = str(e)[:200]
            
            latency = round(time.monotonic() - t0, 2)

            exp_bin, pred_bin = to_binary(expected), to_binary(predicted)
            row = [name, expected, predicted, pred_bin, exp_bin,
                   pred_bin == exp_bin, predicted == expected, latency, error]
            writer.writerow(row)
            rows.append(row)
            print(f"[{i}/{len(eval_items)}] {name}: expected={expected} got={predicted} "
                  f"({'OK' if pred_bin == exp_bin else 'WRONG'}, {latency}s)")

            time.sleep(pace_seconds)

    await archivist.close()
    print_summary(rows, provider, model, run_id)


def print_summary(rows, provider, model, run_id):
    n = len(rows)
    bin_correct = sum(1 for r in rows if r[5])
    fiveway_correct = sum(1 for r in rows if r[6])
    fails = sum(1 for r in rows if r[2] == "FAIL")

    labels = ["ELIGIBLE", "INELIGIBLE", "FAIL"]
    cm = {t: {p: 0 for p in labels} for t in labels}
    for r in rows:
        cm[r[4]][r[3]] += 1

    print(f"\n=== BENCHMARK SUMMARY: {provider}/{model} ===")
    print(f"Run ID: {run_id}")
    print(f"Repos tested: {n}")

    support = {}
    for r in rows:
        support[r[1]] = support.get(r[1], 0) + 1
    print("Expected class support: " + ", ".join(
        f"{k}={support[k]}" for k in CLASSES
        if k in support
    ))
    if any(k not in support for k in CLASSES):
        print("[warn] a class has ZERO support — its per-class metrics would be meaningless.")

    print(f"Binary accuracy (FAIL always counted wrong): {bin_correct/n:.1%}")
    print(f"5-way accuracy: {fiveway_correct/n:.1%}")
    print(f"Failure rate (timeouts/errors/unparseable): {fails/n:.1%}")
    print(f"\nConfusion matrix (rows=expected, cols=predicted):")
    print(f"{'':12}{'ELIGIBLE':>10}{'INELIGIBLE':>12}{'FAIL':>8}")
    for t in labels:
        print(f"{t:12}{cm[t]['ELIGIBLE']:>10}{cm[t]['INELIGIBLE']:>12}{cm[t]['FAIL']:>8}")

    for cls in labels[:2]:
        tp = cm[cls][cls]
        fp = sum(cm[t][cls] for t in labels if t != cls)
        fn = sum(cm[cls][p] for p in labels if p != cls)
        prec = tp / (tp + fp) if (tp + fp) else 0
        rec = tp / (tp + fn) if (tp + fn) else 0
        f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0
        print(f"{cls}: precision={prec:.1%} recall={rec:.1%} f1={f1:.1%}")

    print(f"\nRaw per-repo results: {OUT_DIR / (run_id + '.csv')}")
    print("^ open this CSV directly and read it. No aggregation step hides anything.")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--provider", required=True, choices=["groq", "nim", "gemini"])
    p.add_argument("--model", required=True)
    p.add_argument("--pace", type=float, default=3.0, help="fixed seconds between calls")
    p.add_argument("--refresh", action="store_true", help="re-fetch eval repos instead of using the snapshot")
    args = p.parse_args()

    asyncio.run(run_benchmark(args.provider, args.model, args.pace, refresh=args.refresh))