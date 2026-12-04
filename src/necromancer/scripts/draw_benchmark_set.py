"""Draw the benchmark denominator: 40 from the jar (stratified) + 20 stale repos.

Label-blind sampling: no status column, no heuristic output, no LLM consulted.

  Jar stratum  : 5 languages x 4 star buckets x 2 repos, seeded RNG over github_id.
  Stale stratum: same 5 languages, pushed >12 months, 3 age bands, 4 per language,
                 REST discovery + GraphQL detail (same Tier-1 rules as production).

Emits a snapshot (data/benchmark_draw.json) and a self-contained HTML labeling form.

Usage:
  python -m necromancer.scripts.draw_benchmark_set --seed 20260927
  python -m necromancer.scripts.draw_benchmark_set --html-only
"""
import asyncio
import html
import json
import random
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import typer
from rich.console import Console

from necromancer.utils.readme_stats import (
    LINK_DUMP_PCT,
    MIN_LINK_LINES,
    link_line_count,
    link_line_pct,
    looks_like_link_dump,
)

app = typer.Typer()
console = Console()

DB_PATH = Path("data/necromancer.db")
SNAPSHOT_PATH = Path("data/benchmark_draw.json")
HTML_PATH = Path("tests/fixtures/eval_labeling_form.html")

LANGUAGES = ["Python", "JavaScript", "TypeScript", "Go", "Rust"]
STAR_BUCKETS = [(10, 50), (50, 200), (200, 1000), (1000, 5000)]
PER_CELL = 2
PER_LANG_STALE = 4
STALE_BANDS_DAYS = [365, 900, 1800]

DEPRECATION_MARKERS = ["deprecated", "no longer maintained", "archived"]

RUBRIC = [
    ("MAINTAINED", "ELIGIBLE",
     "Project is alive: recent commits/releases/CI, maintainer is still evolving it."),
    ("COMPLETE", "ELIGIBLE",
     "Scope-bound and finished: works as-is, no abandonment signals, maintainer is not "
     "aiming for new features. Low or no recent commit activity is FINE."),
    ("ABANDONED", "INELIGIBLE",
     "Was useful, then neglected mid-life: stale, no releases, open TODOs or broken deps, "
     "not formally archived, no successor declared."),
    ("DEAD", "INELIGIBLE",
     "Officially done: archived=true, EOL/deprecation notice, 'use X instead' successor, "
     "or empty/placeholder/spam repo."),
    ("GENERATED", "INELIGIBLE",
     "Bot-produced content with no original substance: README is a long list of links "
     f"(link-ratio >= {LINK_DUMP_PCT}% AND >= {MIN_LINK_LINES} '- [name](url)' bullets), "
     "or the description says 'curated list of stars' / auto-updated feed. It is alive by "
     "the clock, but a knowledge corpus gains nothing by storing a copy of everyone else's "
     "links. A short README that is only a nav/plugin/feature list does NOT count."),
]


def _age_days(value: str | None) -> int | None:
    if not value:
        return None
    try:
        pushed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if pushed.tzinfo is None:
        pushed = pushed.replace(tzinfo=UTC)
    return (datetime.now(UTC) - pushed).days


def summarize_deps(deps_json: str | None, limit: int = 4) -> str:
    if not deps_json:
        return "none"
    try:
        data = json.loads(deps_json)
    except (json.JSONDecodeError, TypeError):
        return "unparseable"
    parts = []
    for manifest, payload in data.items():
        names = []
        if isinstance(payload, dict):
            names = list((payload.get("dependencies") or {}).keys())
        head = ", ".join(names[:limit])
        extra = f" (+{len(names) - limit} more)" if len(names) > limit else ""
        parts.append(f"{manifest} -> {head or 'no deps parsed'}{extra}")
    return "; ".join(parts)


def row_from_db(rec: sqlite3.Row, stratum: str) -> dict:
    return {
        "full_name": rec["full_name"],
        "url": f"https://github.com/{rec['full_name']}",
        "stratum": stratum,
        "stars": rec["stars"],
        "language": rec["language"],
        "description": rec["description"],
        "created_at": rec["created_at"],
        "pushed_at": rec["pushed_at"],
        "pushed_days_ago": _age_days(rec["pushed_at"]),
        "license": rec["license"] or "none",
        "size_kb": rec["size_kb"],
        "topics": json.loads(rec["topics"]) if rec["topics"] else [],
        "readme": rec["readme"],
        "file_tree": rec["file_tree"],
        "deps": summarize_deps(rec["deps"]),
        "source_note": "",
    }


def draw_jar(seed: int) -> list[dict]:
    """40 repos: 5 languages x 4 star buckets x 2, seeded RNG over sorted github_id."""
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    rng = random.Random(seed)
    rows = []
    try:
        for lang in LANGUAGES:
            for lo, hi in STAR_BUCKETS:
                ids = [
                    r["github_id"]
                    for r in con.execute(
                        "SELECT github_id FROM repos WHERE language = ? AND stars BETWEEN ? AND ? "
                        "ORDER BY github_id",
                        (lang, lo, hi),
                    )
                ]
                if len(ids) < PER_CELL:
                    console.print(f"[yellow]cell {lang} {lo}-{hi} only has {len(ids)} repos[/yellow]")
                    continue
                chosen = rng.sample(ids, PER_CELL)
                marks = ",".join("?" * len(chosen))
                for rec in con.execute(
                    f"SELECT * FROM repos WHERE github_id IN ({marks}) ORDER BY github_id", chosen
                ):
                    rows.append(row_from_db(rec, "jar"))
    finally:
        con.close()
    console.print(f"[green]Jar stratum: {len(rows)} repos[/green]")
    return rows


def _tier1_passes(description: str | None) -> bool:
    desc = (description or "").lower()
    return not any(marker in desc for marker in DEPRECATION_MARKERS)


async def pull_stale(seed: int) -> list[dict]:
    """20 repos: same 5 languages, pushed > 12 months, 4 per language across 3 age bands."""
    from necromancer.github.client import GitHubClient
    from necromancer.github.graphql_client import GraphQLClient

    rng = random.Random(seed + 1)
    rest = GitHubClient()
    gql = GraphQLClient()
    today = datetime.now(UTC).date()
    picked: dict[str, list[dict]] = {}

    try:
        for lang in LANGUAGES:
            pool: dict[int, dict] = {}
            skipped_tier1 = 0
            for days in STALE_BANDS_DAYS:
                cutoff = today - timedelta(days=days)
                query = (
                    f"language:{lang} stars:10..5000 pushed:<{cutoff.isoformat()} "
                    "fork:false archived:false"
                )
                result = await rest.search_repos(query, per_page=100, page=1, sort="updated")
                for item in result.get("items", []):
                    if not _tier1_passes(item.get("description")):
                        skipped_tier1 += 1
                        continue
                    pool[item["id"]] = item
                await asyncio.sleep(1)

            if len(pool) < PER_LANG_STALE:
                console.print(f"[yellow]stale pool for {lang} is only {len(pool)}[/yellow]")
            chosen = rng.sample(sorted(pool), min(PER_LANG_STALE, len(pool)))
            console.print(
                f"  {lang}: pool={len(pool)} picked={len(chosen)} "
                f"(tier-1 skipped {skipped_tier1})"
            )
            for gid in chosen:
                picked.setdefault(lang, []).append(pool[gid])

        targets = [(lang, item) for lang, items in picked.items() for item in items]
        rows = []
        for lang, item in targets:
            owner, name = item["full_name"].split("/")
            detail = await gql.fetch_repo(owner, name, [lang])
            if not detail:
                console.print(f"[yellow]GraphQL failed for {item['full_name']}, skipping[/yellow]")
                continue
            rows.append({
                "full_name": item["full_name"],
                "url": f"https://github.com/{item['full_name']}",
                "stratum": "stale",
                "stars": detail.get("stars", item.get("stargazers_count", 0)),
                "language": detail.get("language") or item.get("language") or lang,
                "description": detail.get("description") or item.get("description"),
                "created_at": detail.get("created_at") or item.get("created_at"),
                "pushed_at": detail.get("pushed_at") or item.get("pushed_at"),
                "pushed_days_ago": _age_days(detail.get("pushed_at") or item.get("pushed_at")),
                "license": detail.get("license") or "none",
                "size_kb": item.get("size", 0),
                "topics": item.get("topics", []),
                "readme": detail.get("readme"),
                "file_tree": detail.get("file_tree"),
                "deps": summarize_deps(detail.get("deps")),
                "source_note": "",
            })
        console.print(f"[green]Stale stratum: {len(rows)} repos[/green]")
        return rows
    finally:
        await rest.close()
        await gql.close()


def build_html(rows: list[dict], seed: int) -> str:
    rubric_html = "".join(
        f"<tr><td class='lab'>{html.escape(name)}</td><td class='bin'>{html.escape(binary)}</td>"
        f"<td>{html.escape(desc)}</td></tr>"
        for name, binary, desc in RUBRIC
    )

    blocks = []
    for i, row in enumerate(rows, 1):
        readme = row.get("readme") or "(no README in snapshot)"
        model_view = readme[:2000] + ("..." if len(readme) > 2000 else "")
        tail = readme[2000:]
        tail_cap = 300_000
        tail_shown = tail[:tail_cap]
        tail_note = (
            f" ({len(tail) - len(tail_shown)} chars omitted)"
            if len(tail) > len(tail_shown)
            else ""
        )
        raw_readme = row.get("readme")
        lr = link_line_pct(raw_readme)
        lc = link_line_count(raw_readme)
        lr_cls = " lr hot" if looks_like_link_dump(raw_readme) else " lr"
        age = row.get("pushed_days_ago")
        age_str = f"{age} days ago" if age is not None else "unknown"
        topics = ", ".join(row.get("topics") or []) or "none"
        desc = row.get("description") or "(no description)"
        radios = "".join(
            f"<label class='opt'><input type='radio' name='lbl{i}' value='{name}' "
            f"data-repo='{html.escape(row['full_name'])}'> <span>{name}</span></label>"
            for name, _, _ in RUBRIC
        )
        blocks.append(f"""
    <section class="card" data-repo="{html.escape(row['full_name'])}">
      <header>
        <span class="idx">#{i:02d}</span>
        <a class="name" href="{html.escape(row['url'])}" target="_blank" rel="noopener">{html.escape(row['full_name'])}</a>
        <span class="pill {row['stratum']}">{row['stratum']}</span>
        <span class="prog-note"></span>
      </header>
      <div class="meta">
        <span>{row['stars']} stars</span><span>{html.escape(str(row.get('language') or '?'))}</span>
        <span>created {html.escape(str(row.get('created_at') or '?')[:10])}</span>
        <span>pushed {html.escape(str(row.get('pushed_at') or '?')[:10])} ({age_str})</span>
        <span>{html.escape(str(row.get('license') or 'none'))}</span>
        <span>{row.get('size_kb') or 0} KB</span>
        <span class="{lr_cls}">link-ratio {lr}% ({lc} links)</span>
      </div>
      <p class="desc">{html.escape(str(desc))}</p>
      <p class="deps"><b>deps:</b> {html.escape(str(row.get('deps') or 'none'))}</p>
      <p class="topics"><b>topics:</b> {html.escape(topics)}</p>
      <p class="files"><b>files:</b> {html.escape(str(row.get('file_tree') or '(not fetched)'))}</p>
      <details><summary>README — first 2000 chars (exactly what the Archivist model sees, {len(readme)} total)</summary>
        <pre>{html.escape(model_view)}</pre>
      </details>
      {f'<details><summary>README — remainder (chars 2001+{tail_note})</summary><pre>{html.escape(tail_shown)}</pre></details>' if tail_shown else ''}
      <div class="labels">{radios}</div>
      <input class="notes" type="text" placeholder="optional notes / why" data-repo="{html.escape(row['full_name'])}">
    </section>""")

    payload = json.dumps([
        {"full_name": r["full_name"], "language": r.get("language"), "stratum": r["stratum"]}
        for r in rows
    ])

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Necromancer — benchmark labeling ({len(rows)} repos)</title>
<style>
  :root {{ --bg:#0d1117; --card:#161b22; --line:#30363d; --fg:#e6edf3; --mut:#8b949e;
           --ok:#238636; --warn:#d29922; --bad:#da3633; --acc:#58a6ff; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--fg);
         font:15px/1.5 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; }}
  .top {{ position:sticky; top:0; z-index:5; background:#0d1117f5; backdrop-filter:blur(6px);
          border-bottom:1px solid var(--line); padding:8px 20px; }}
  .bar {{ display:flex; gap:12px; align-items:center; justify-content:space-between;
          flex-wrap:wrap; }}
  h1 {{ margin:0; font-size:14.5px; font-weight:700; }}
  .collapsible {{ display:none; }}
  .top.open .collapsible {{ display:block; padding-bottom:4px; }}
  .rubric {{ width:100%; border-collapse:collapse; margin:10px 0 4px; font-size:13px; }}
  .rubric td,.rubric th {{ border:1px solid var(--line); padding:6px 8px; text-align:left; }}
  .rubric .lab {{ color:var(--acc); font-weight:700; white-space:nowrap; }}
  .rubric .bin {{ white-space:nowrap; }}
  .btns {{ display:flex; gap:8px; align-items:center; flex-wrap:wrap; }}
  button {{ background:var(--ok); color:#fff; border:0; border-radius:6px; padding:6px 13px;
            font:inherit; font-size:13.5px; font-weight:700; cursor:pointer; }}
  button.ghost {{ background:transparent; border:1px solid var(--line); color:var(--mut); font-weight:400; }}
  #count {{ color:var(--mut); font-size:13.5px; }}
  #count b {{ color:var(--acc); }}
  main {{ max-width:900px; margin:0 auto; padding:20px; }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:10px;
           padding:16px; margin-bottom:16px; }}
  .card.done {{ border-color:var(--ok); }}
  .card header {{ display:flex; gap:10px; align-items:center; margin-bottom:8px; flex-wrap:wrap; }}
  .idx {{ color:var(--mut); }}
  .name {{ color:var(--acc); text-decoration:none; font-weight:700; font-size:16px; }}
  .name:hover {{ text-decoration:underline; }}
  .pill {{ font-size:11px; border:1px solid var(--line); border-radius:20px; padding:1px 9px;
           color:var(--mut); text-transform:uppercase; }}
  .pill.stale {{ border-color:var(--warn); color:var(--warn); }}
  .meta {{ display:flex; gap:14px; flex-wrap:wrap; color:var(--mut); font-size:12px; margin-bottom:8px; }}
  .lr.hot {{ color:var(--warn); font-weight:700; }}
  .desc {{ margin:6px 0; }}
  .deps,.topics,.files {{ margin:4px 0; font-size:13px; color:#c9d1d9; word-break:break-word; }}
  details {{ margin:8px 0; }}
  summary {{ cursor:pointer; color:var(--mut); font-size:13px; }}
  pre {{ white-space:pre-wrap; word-break:break-word; background:#0d1117; border:1px solid var(--line);
        border-radius:6px; padding:10px; font-size:12.5px; color:#c9d1d9; }}
  .labels {{ display:flex; gap:8px; flex-wrap:wrap; margin-top:10px; }}
  .opt {{ border:1px solid var(--line); border-radius:6px; padding:6px 10px; cursor:pointer;
          font-size:13px; user-select:none; }}
  .opt:has(input:checked) {{ border-color:var(--acc); background:#1f6feb22; }}
  .notes {{ width:100%; margin-top:10px; background:#0d1117; border:1px solid var(--line);
            border-radius:6px; padding:8px 10px; color:var(--fg); font:inherit; font-size:13px; }}
  .legend {{ color:var(--mut); font-size:13px; margin:4px 0 14px; }}
</style>
</head>
<body>
<div class="top" id="top">
  <div class="bar">
    <h1>Necromancer benchmark — hand-label {len(rows)} repos (seed {seed})</h1>
    <div class="btns">
      <button class="ghost" id="rubric-btn">Show rubric</button>
      <button id="export">Export labels (JSON)</button>
      <button class="ghost" id="clear">Clear all</button>
      <span id="count"></span>
    </div>
  </div>
  <div class="collapsible">
    <div class="legend">40 jar (random pick of the corpus) + 20 stale (pushed &gt;12mo).
    Label-blind draw: the pipeline's own opinion was hidden from this sheet on purpose.</div>
    <table class="rubric">
      <tr><th>label</th><th>binary</th><th>definition (the law for this benchmark)</th></tr>
      {rubric_html}
    </table>
  </div>
</div>
<main>
{"".join(blocks)}
</main>
<script type="application/json" id="roster">{payload}</script>
<script>
const KEY = 'necro_eval_labels_v1';
const repoEls = [...document.querySelectorAll('.card')];
const roster = JSON.parse(document.getElementById('roster').textContent);

function load() {{ try {{ return JSON.parse(localStorage.getItem(KEY)) || {{}}; }} catch(e) {{ return {{}}; }} }}
function save(state) {{ localStorage.setItem(KEY, JSON.stringify(state)); }}

function restore() {{
  const state = load();
  repoEls.forEach((el, i) => {{
    const name = el.dataset.repo;
    const rec = state[name] || {{}};
    if (rec.label) {{
      const input = el.querySelector(`input[value="${{rec.label}}"]`);
      if (input) input.checked = true;
    }}
    if (rec.note) el.querySelector('.notes').value = rec.note;
  }});
  refresh();
}}

function refresh() {{
  let n = 0;
  repoEls.forEach(el => {{
    const checked = el.querySelector('input:checked');
    el.classList.toggle('done', !!checked);
    el.querySelector('.prog-note').textContent = checked ? 'labelled' : '';
    if (checked) n++;
  }});
  document.getElementById('count').innerHTML = `<b>${{n}}</b> / ${{roster.length}} labelled`;
}}

document.addEventListener('change', e => {{
  if (e.target.type !== 'radio') return;
  const state = load();
  const card = e.target.closest('.card');
  state[card.dataset.repo] = state[card.dataset.repo] || {{}};
  state[card.dataset.repo].label = e.target.value;
  save(state); refresh();
}});
document.addEventListener('input', e => {{
  if (!e.target.classList.contains('notes')) return;
  const state = load();
  const name = e.target.dataset.repo;
  state[name] = state[name] || {{}};
  state[name].note = e.target.value;
  save(state);
}});

document.getElementById('export').onclick = () => {{
  const state = load();
  const missing = roster.filter(r => !(state[r.full_name] && state[r.full_name].label));
  if (missing.length) {{
    const go = confirm(`${{missing.length}} of ${{roster.length}} still unlabelled:\\n\\n` +
      missing.slice(0, 15).map(m => '  ' + m.full_name).join('\\n') +
      (missing.length > 15 ? '\\n  ...' : '') + '\\n\\nExport anyway?');
    if (!go) return;
  }}
  const out = roster.map(r => {{
    const rec = state[r.full_name] || {{}};
    return {{
      full_name: r.full_name,
      expected: rec.label || null,
      reason: rec.note || '',
      language: r.language,
      stratum: r.stratum
    }};
  }});
  const blob = new Blob([JSON.stringify(out, null, 2)], {{type: 'application/json'}});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'eval_labels.json';
  a.click();
  URL.revokeObjectURL(a.href);
}};

document.getElementById('clear').onclick = () => {{
  if (!confirm('Wipe every label in this form?')) return;
  localStorage.removeItem(KEY);
  document.querySelectorAll('input[type=radio]').forEach(i => i.checked = false);
  document.querySelectorAll('.notes').forEach(i => i.value = '');
  refresh();
}};

const RKEY = 'necro_eval_rubric_open';
const topBar = document.getElementById('top');
const rubricBtn = document.getElementById('rubric-btn');
function setRubric(isOpen) {{
  topBar.classList.toggle('open', isOpen);
  rubricBtn.textContent = isOpen ? 'Hide rubric' : 'Show rubric';
  localStorage.setItem(RKEY, isOpen ? '1' : '0');
}}
rubricBtn.onclick = () => setRubric(!topBar.classList.contains('open'));
setRubric(localStorage.getItem(RKEY) === '1');

restore();
</script>
</body>
</html>
"""


@app.command()
def main(
    seed: int = typer.Option(20260927, "--seed", help="RNG seed — reruns reproduce the draw"),
    html_only: bool = typer.Option(False, "--html-only", help="Rebuild HTML from existing snapshot"),
):
    if html_only:
        if not SNAPSHOT_PATH.exists():
            console.print("[red]No snapshot at data/benchmark_draw.json — run a full draw first.[/red]")
            raise typer.Exit(1)
        rows = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))["rows"]
        seed = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))["seed"]
    else:
        rows = draw_jar(seed)
        rows += asyncio.run(pull_stale(seed))
        seen = set()
        deduped = []
        for r in rows:
            if r["full_name"] in seen:
                continue
            seen.add(r["full_name"])
            deduped.append(r)
        rows = deduped
        snapshot = {
            "seed": seed,
            "generated_at": datetime.now(UTC).isoformat(),
            "count": len(rows),
            "rows": rows,
        }
        SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
        SNAPSHOT_PATH.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
        console.print(f"[green]Snapshot: {SNAPSHOT_PATH} ({len(rows)} repos)[/green]")

    HTML_PATH.parent.mkdir(parents=True, exist_ok=True)
    HTML_PATH.write_text(build_html(rows, seed), encoding="utf-8")
    jar = sum(1 for r in rows if r["stratum"] == "jar")
    console.print(f"[bold green]Form: {HTML_PATH} ({jar} jar + {len(rows) - jar} stale)[/bold green]")
    console.print("[dim]Open it in a browser, label, then hit 'Export labels (JSON)'.[/dim]")


if __name__ == "__main__":
    app()
