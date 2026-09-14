import asyncio
import json
from pathlib import Path
import typer
from rich.console import Console
from rich.table import Table

from necromancer.db.session import init_db
from necromancer.db.models import Repo, RepoStatus
from necromancer.github.client import GitHubClient
from necromancer.agents.archivist import get_archivist, ArchivistResult

app = typer.Typer()
console = Console()

EVAL_PATH = Path("tests/fixtures/eval_repos.json")


# Map 4-way labels to binary
ELIGIBLE_LABELS = {"COMPLETE", "MAINTAINED"}
INELIGIBLE_LABELS = {"ABANDONED", "DEAD"}

def to_binary(label: str) -> str:
    if label in ELIGIBLE_LABELS:
        return "ELIGIBLE"
    elif label in INELIGIBLE_LABELS:
        return "INELIGIBLE"
    return "UNKNOWN"


def load_eval_set() -> list[dict]:
    with open(EVAL_PATH) as f:
        return json.load(f)


async def fetch_eval_repos(client: GitHubClient, eval_items: list[dict]) -> dict[str, Repo]:
    """Fetch full data for eval repos from GitHub."""
    repos = {}
    total = len(eval_items)
    for idx, item in enumerate(eval_items, 1):
        full_name = item["full_name"]
        owner, name = full_name.split("/")
        console.print(f"[{idx}/{total}] Fetching {full_name}...")
        try:
            repo_data = await client.get_repo(owner, name)
            readme = await client.get_readme(owner, name)
            issues = await client.get_issues(owner, name, per_page=20)

            from necromancer.utils.deps import parse_dependencies
            MANIFEST_FILES = ["package.json", "requirements.txt", "pyproject.toml", "Cargo.toml", "go.mod"]
            deps = {}
            for manifest in MANIFEST_FILES:
                content = await client.get_file_content(owner, name, manifest)
                if content:
                    parsed = parse_dependencies(manifest, content)
                    if parsed:
                        deps[manifest] = parsed
                    break

            repo = Repo(
                github_id=repo_data["id"],
                full_name=repo_data["full_name"],
                description=repo_data["description"],
                stars=repo_data["stargazers_count"],
                language=repo_data["language"],
                topics=json.dumps(repo_data.get("topics", [])),
                pushed_at=repo_data["pushed_at"],
                created_at=repo_data["created_at"],
                license=repo_data.get("license", {}).get("spdx_id") if repo_data.get("license") else None,
                size_kb=repo_data["size"],
                default_branch=repo_data["default_branch"],
                readme=readme,
                deps=json.dumps(deps) if deps else None,
                status=RepoStatus.UNKNOWN,
            )
            repos[full_name] = repo
        except Exception as e:
            console.print(f"[red]Failed to fetch {full_name}: {e}[/red]")
        await asyncio.sleep(0.5)
    return repos


def evaluate_binary(predictions: dict[str, ArchivistResult], eval_items: list[dict]) -> dict:
    """Compute binary (ELIGIBLE vs INELIGIBLE) metrics + 4-way sub-metrics."""
    y_true_4 = [item["expected"] for item in eval_items]
    y_pred_4 = [predictions[item["full_name"]].status.value for item in eval_items]
    
    y_true_bin = [to_binary(t) for t in y_true_4]
    y_pred_bin = [to_binary(p) for p in y_pred_4]
    
    # Binary metrics
    labels_bin = ["ELIGIBLE", "INELIGIBLE"]
    cm_bin = {l: {l2: 0 for l2 in labels_bin} for l in labels_bin}
    for t, p in zip(y_true_bin, y_pred_bin):
        cm_bin[t][p] += 1
    
    metrics_bin = {}
    for label in labels_bin:
        tp = cm_bin[label][label]
        fp = sum(cm_bin[l][label] for l in labels_bin if l != label)
        fn = sum(cm_bin[label][l] for l in labels_bin if l != label)
        prec = tp / (tp + fp) if (tp + fp) > 0 else 0
        rec = tp / (tp + fn) if (tp + fn) > 0 else 0
        f1 = 2 * prec * rec / (prec + rec) if (prec + rec) > 0 else 0
        metrics_bin[label] = {"precision": prec, "recall": rec, "f1": f1, "support": tp + fn}
    
    macro_f1_bin = sum(m["f1"] for m in metrics_bin.values()) / len(labels_bin)
    accuracy_bin = sum(1 for t, p in zip(y_true_bin, y_pred_bin) if t == p) / len(y_true_bin)
    
    # 4-way metrics (secondary)
    labels_4 = ["COMPLETE", "MAINTAINED", "ABANDONED", "DEAD"]
    cm_4 = {l: {l2: 0 for l2 in labels_4} for l in labels_4}
    for t, p in zip(y_true_4, y_pred_4):
        p_clean = p if p in labels_4 else "ABANDONED"
        cm_4[t][p_clean] += 1
    
    metrics_4 = {}
    for label in labels_4:
        tp = cm_4[label][label]
        fp = sum(cm_4[l][label] for l in labels_4 if l != label)
        fn = sum(cm_4[label][l] for l in labels_4 if l != label)
        prec = tp / (tp + fp) if (tp + fp) > 0 else 0
        rec = tp / (tp + fn) if (tp + fn) > 0 else 0
        f1 = 2 * prec * rec / (prec + rec) if (prec + rec) > 0 else 0
        metrics_4[label] = {"precision": prec, "recall": rec, "f1": f1, "support": tp + fn}
    
    macro_f1_4 = sum(m["f1"] for m in metrics_4.values()) / len(labels_4)
    accuracy_4 = sum(1 for t, p in zip(y_true_4, y_pred_4) if t == p) / len(y_true_4)
    
    return {
        # Primary: binary
        "binary": {
            "accuracy": accuracy_bin,
            "macro_f1": macro_f1_bin,
            "per_class": metrics_bin,
            "confusion_matrix": cm_bin,
        },
        # Secondary: 4-way
        "four_way": {
            "accuracy": accuracy_4,
            "macro_f1": macro_f1_4,
            "per_class": metrics_4,
            "confusion_matrix": cm_4,
        },
        "predictions": {k: v.status.value for k, v in predictions.items()},
    }


def print_results(name: str, results: dict):
    bin_r = results["binary"]
    four_r = results["four_way"]
    
    console.print(f"\n[bold cyan]{name} Results (PRIMARY: Binary)[/bold cyan]")
    console.print(f"Binary Accuracy: {bin_r['accuracy']:.1%}")
    console.print(f"Binary Macro F1: {bin_r['macro_f1']:.1%}")
    
    table = Table(title="Binary Per-Class Metrics (Primary)")
    table.add_column("Class")
    table.add_column("Precision")
    table.add_column("Recall")
    table.add_column("F1")
    table.add_column("Support")
    for label, m in bin_r["per_class"].items():
        table.add_row(label, f"{m['precision']:.1%}", f"{m['recall']:.1%}", f"{m['f1']:.1%}", str(m["support"]))
    console.print(table)
    
    cm_table = Table(title="Binary Confusion Matrix")
    cm_table.add_column("True \\ Pred", style="bold")
    for label in ["ELIGIBLE", "INELIGIBLE"]:
        cm_table.add_column(label)
    for true_label in ["ELIGIBLE", "INELIGIBLE"]:
        row = [true_label]
        for pred_label in ["ELIGIBLE", "INELIGIBLE"]:
            row.append(str(bin_r["confusion_matrix"][true_label][pred_label]))
        cm_table.add_row(*row)
    console.print(cm_table)
    
    console.print(f"\n[bold yellow]{name} Results (SECONDARY: 4-Way)[/bold yellow]")
    console.print(f"4-Way Accuracy: {four_r['accuracy']:.1%}")
    console.print(f"4-Way Macro F1: {four_r['macro_f1']:.1%}")
    
    table4 = Table(title="4-Way Per-Class Metrics")
    table4.add_column("Class")
    table4.add_column("Precision")
    table4.add_column("Recall")
    table4.add_column("F1")
    table4.add_column("Support")
    for label, m in four_r["per_class"].items():
        table4.add_row(label, f"{m['precision']:.1%}", f"{m['recall']:.1%}", f"{m['f1']:.1%}", str(m["support"]))
    console.print(table4)
    
    cm4_table = Table(title="4-Way Confusion Matrix")
    cm4_table.add_column("True \\ Pred", style="bold")
    for label in ["COMPLETE", "MAINTAINED", "ABANDONED", "DEAD"]:
        cm4_table.add_column(label)
    for true_label in ["COMPLETE", "MAINTAINED", "ABANDONED", "DEAD"]:
        row = [true_label]
        for pred_label in ["COMPLETE", "MAINTAINED", "ABANDONED", "DEAD"]:
            row.append(str(four_r["confusion_matrix"][true_label][pred_label]))
        cm4_table.add_row(*row)
    console.print(cm4_table)


async def run_eval(provider: str, limit: int):
    init_db()
    eval_items = load_eval_set()
    if limit:
        eval_items = eval_items[:limit]

    console.print(f"[green]Running evaluation with {provider} on {len(eval_items)} repos[/green]")

    client = GitHubClient()
    archivist = await get_archivist(provider)
    try:
        repos = await fetch_eval_repos(client, eval_items)

        # Filter eval_items to only those successfully fetched
        fetched_names = set(repos.keys())
        eval_items = [item for item in eval_items if item["full_name"] in fetched_names]

        predictions = {}
        total = len(repos)
        for idx, (full_name, repo) in enumerate(repos.items(), 1):
            console.print(f"[{idx}/{total}] Classifying {full_name}...")
            result = await archivist.classify(repo)
            predictions[full_name] = result

        results = evaluate_binary(predictions, eval_items)
        print_results(provider.upper(), results)

        output = {
            "provider": provider,
            "results": results,
            "details": {
                k: {"status": v.status.value, "reason": v.reason, "heuristic_confidence": v.heuristic.confidence if v.heuristic else None}
                for k, v in predictions.items()
            },
        }
        out_path = Path(f"eval_results_{provider}.json")
        with open(out_path, "w") as f:
            json.dump(output, f, indent=2, default=str)
        console.print(f"\n[green]Saved detailed results to {out_path}[/green]")

    finally:
        await client.close()
        await archivist.close()


@app.command()
def main(
    provider: str = typer.Option("groq", "--provider", "-p", help="nvidia or groq"),
    limit: int = typer.Option(0, "--limit", "-n", help="Limit eval items (0=all)"),
):
    asyncio.run(run_eval(provider, limit))


if __name__ == "__main__":
    app()