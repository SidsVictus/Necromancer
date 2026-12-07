"""necromancer domains: discover topical domains from the embeddings."""
from __future__ import annotations

import json
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

console = Console()
domains_app = typer.Typer(help="Topical domains found in the corpus (no fixed list).", no_args_is_help=True)


@domains_app.command("build")
def build(
    dry_run: bool = typer.Option(False, "--dry-run", help="Cluster and name, but write nothing."),
    report: Path | None = typer.Option(None, "--report", help="Also write the validation report to this file."),
) -> None:
    """Re-cluster every embedded repo, name the domains, and store them.
    Domains that are recognisably the same keep their id, slug and name."""
    from necromancer.clustering.domains import build_domains, format_report
    from necromancer.db.session import init_db

    init_db()
    result = build_domains(dry_run=dry_run)
    m = result.metrics
    console.print(
        f"[green]{len(result.domains)} domains[/green] from {result.embedded} embedded repos "
        f"({result.total_repos} in the database). With a domain: {m.get('assigned_share', 0):.1%}. "
        f"Silhouette {m.get('silhouette', 0):.3f}. Parameters: {result.params}."
    )
    console.print(
        f"Kept {result.kept} from the previous build, created {result.created}, retired {len(result.retired)}."
        + ("  [yellow](dry run: nothing written)[/yellow]" if dry_run else "")
    )
    table = Table(show_lines=False)
    for col in ("Domain", "Slug", "Repos", "Eligible", "Keywords"):
        table.add_column(col)
    for d in result.domains:
        table.add_row(d.name, d.slug, str(d.repo_count), str(d.eligible_count), ", ".join(d.keywords[:6]))
    console.print(table)
    if report and not dry_run:
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(format_report(build=result), encoding="utf-8")
        console.print(f"Report written to {report}")


@domains_app.command("assign")
def assign() -> None:
    """Place repos that have a vector but no domain (new arrivals) in the
    nearest existing domain, without re-clustering."""
    from necromancer.clustering.domains import assign_unplaced
    from necromancer.db.session import init_db

    init_db()
    placed, left = assign_unplaced()
    console.print(f"Placed {placed} repos; {left} stay without a domain.")


@domains_app.command("list")
def list_domains() -> None:
    """Show the stored domains, largest first."""
    from necromancer.db.models import Domain
    from necromancer.db.session import get_session, init_db

    init_db()
    with get_session() as session:
        rows = session.query(Domain).order_by(Domain.repo_count.desc()).all()
        table = Table()
        for col in ("Domain", "Slug", "Repos", "Eligible", "Name from"):
            table.add_column(col)
        for d in rows:
            table.add_row(d.name, d.slug or "", str(d.repo_count), str(d.eligible_count), d.name_source or "")
    if not rows:
        console.print("No domains yet. Run `necromancer domains build`.")
        return
    console.print(table)


@domains_app.command("show")
def show(slug: str = typer.Argument(..., help="The domain's slug, from `domains list`."),
         limit: int = typer.Option(20, "--limit", "-n")) -> None:
    """One domain: its blurb, keywords and eligible members."""
    from necromancer.db.models import ELIGIBLE_STATUSES, Domain, Repo
    from necromancer.db.session import get_session, init_db

    init_db()
    with get_session() as session:
        d = session.query(Domain).filter(Domain.slug == slug).first()
        if d is None:
            console.print(f"[red]No domain with slug {slug!r}.[/red]")
            raise typer.Exit(1)
        console.print(f"[bold]{d.name}[/bold]  [{d.slug}]  {d.repo_count} repos, {d.eligible_count} eligible")
        console.print(d.blurb or "")
        console.print("Keywords: " + ", ".join(json.loads(d.keywords or "[]")))
        repos = (
            session.query(Repo)
            .filter(Repo.domain_id == d.id, Repo.status.in_([s.value for s in ELIGIBLE_STATUSES]))
            .order_by(Repo.quality_score.desc().nulls_last(), Repo.full_name)
            .limit(limit)
            .all()
        )
        table = Table()
        for col in ("Repo", "Language", "Description"):
            table.add_column(col)
        for r in repos:
            table.add_row(r.full_name, r.language or "", (r.description or "")[:90])
    console.print(table)


@domains_app.command("rename")
def rename(
    slug: str = typer.Argument(...),
    name: str = typer.Argument(..., help="The new name."),
    blurb: str | None = typer.Option(None, "--blurb"),
) -> None:
    """Give a domain a name by hand. It survives rebuilds while the cluster does."""
    from necromancer.clustering.domains import rename_domain
    from necromancer.db.session import init_db

    init_db()
    if not rename_domain(slug, name, blurb, source="manual"):
        console.print(f"[red]No domain with slug {slug!r}.[/red]")
        raise typer.Exit(1)
    console.print(f"Renamed {slug} to {name!r}.")


@domains_app.command("report")
def report(out: Path = typer.Option(Path("data/domains_report.txt"), "--out", "-o")) -> None:
    """Write a validation report: sizes, share placed, validity, and keywords
    and ten central members per domain, so a person can judge the grouping."""
    from necromancer.clustering.domains import format_report
    from necromancer.db.session import init_db

    init_db()
    text = format_report()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    console.print(f"Report written to {out}")


def register(app: typer.Typer) -> None:
    app.add_typer(domains_app, name="domains")
