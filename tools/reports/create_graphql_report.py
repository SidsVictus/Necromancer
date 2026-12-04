"""Generate GraphQL Efficiency Report — final version."""
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import numpy as np
from docx import Document
from docx.shared import Inches, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT
from pathlib import Path
import io

OUTPUT = Path(__file__).parent / "docs" / "gql_efficiency_final.docx"


def create_chart():
    fig, ax = plt.subplots(figsize=(14, 7))
    fig.patch.set_facecolor('#0d1117')
    ax.set_facecolor('#0d1117')

    stages = [
        'Search\n(REST)',
        'Tier 1\nFilter',
        'FETCH\n(GraphQL)',
        'Tier 2\nFilter',
        'LLM\nClassify',
    ]
    x_positions = [0, 2.5, 5, 7.5, 10]
    heights = [1.0, 0.65, 0.65, 0.45, 0.45]

    bar_colors = ['#58a6ff', '#3fb950', '#f0883e', '#3fb950', '#a371f7']
    glow_colors = ['#1f6feb', '#238636', '#da3633', '#238636', '#8957e5']

    for i, (x, h, color, glow) in enumerate(zip(x_positions, heights, bar_colors, glow_colors)):
        ax.bar(x, h + 0.04, width=1.0, color=glow, alpha=0.15, edgecolor='none')
        ax.bar(x, h, width=0.85, color=color, alpha=0.85, edgecolor=color, linewidth=1.5)

    for i in range(len(stages) - 1):
        ax.annotate('', xy=(x_positions[i+1] - 0.8, heights[i+1] + 0.1),
                    xytext=(x_positions[i] + 0.8, heights[i] + 0.1),
                    arrowprops=dict(arrowstyle='->', color='#8b949e', lw=1.8))

    labels_main = ['1M repos', 'State filter', 'Measured', 'Content filter', 'Final output']
    for i, (x, h, label) in enumerate(zip(x_positions, heights, labels_main)):
        ax.text(x, h + 0.12, label, ha='center', va='bottom',
                fontsize=9, color='#c9d1d9', fontweight='bold', fontfamily='monospace')

    costs = ['~10K calls\n(3 hours)', '', '1 pt/repo\n(5K/hr)', '', 'Varies\nby provider']
    time_labels = ['3 hours', 'instant', '8.3 days for 1M', 'instant', 'to be measured']
    for i, (x, cost, t) in enumerate(zip(x_positions, costs, time_labels)):
        ax.text(x, -0.1, cost, ha='center', va='top',
                fontsize=8, color='#8b949e', fontfamily='monospace', linespacing=1.3)
        ax.text(x, -0.26, t, ha='center', va='top',
                fontsize=8, color='#58a6ff', fontweight='bold', fontfamily='monospace')

    stage_colors = ['#c9d1d9', '#c9d1d9', '#f0883e', '#c9d1d9', '#c9d1d9']
    for i, (x, stage) in enumerate(zip(x_positions, stages)):
        ax.text(x, -0.4, stage, ha='center', va='top',
                fontsize=11, color=stage_colors[i], fontweight='bold', fontfamily='monospace')

    # Single merged callout — blue border, human-readable
    props = dict(boxstyle='round,pad=0.5', facecolor='#161b22', edgecolor='#58a6ff', linewidth=2)
    ax.text(5, 1.15,
            '  Verified: 1 point per GraphQL query  →  5,000 repos/hr  →  8.3 days for 1M repos  ',
            ha='center', va='center', fontsize=10, color='#f0f6fc',
            fontfamily='monospace', fontweight='bold', bbox=props)

    legend_items = [
        mpatches.Patch(color='#58a6ff', label='REST — GitHub Search API'),
        mpatches.Patch(color='#f0883e', label='GraphQL — GitHub Data API'),
        mpatches.Patch(color='#3fb950', label='Heuristic Filter (free)'),
        mpatches.Patch(color='#a371f7', label='LLM Classification'),
    ]
    ax.legend(handles=legend_items, loc='upper right', fontsize=8,
              facecolor='#161b22', edgecolor='#30363d', labelcolor='#c9d1d9',
              framealpha=0.9)

    ax.set_xlim(-1.5, 11.5)
    ax.set_ylim(-0.52, 1.35)
    ax.axis('off')

    for y in [0, 0.25, 0.5, 0.75, 1.0]:
        ax.axhline(y=y, color='#21262d', linewidth=0.5, linestyle='--', alpha=0.5)

    ax.text(5, 1.32, 'Necromancer Pipeline — REST + GraphQL Efficiency',
            ha='center', va='center', fontsize=14, color='#f0f6fc',
            fontweight='bold', fontfamily='monospace')

    plt.tight_layout()
    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=180, bbox_inches='tight',
                facecolor='#0d1117', edgecolor='none')
    buf.seek(0)
    plt.close()
    return buf


def create_doc():
    doc = Document()

    title = doc.add_heading('GraphQL Use Efficiency', level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    doc.add_paragraph('')

    p = doc.add_paragraph()
    run = p.add_run('Key Finding: ')
    run.bold = True
    run.font.size = Pt(12)
    run = p.add_run(
        'GitHub\'s GraphQL API charges a flat 1 point per small query, not per-node. '
        'Our optimized query (repo metadata + README + 1 language-conditional dependency file + 3 issues) '
        'costs exactly 1 point. This is 4x faster than the REST approach and 40x faster than initial estimates.'
    )
    run.font.size = Pt(11)

    doc.add_paragraph('')

    doc.add_heading('How the Pipeline Works', level=2)
    doc.add_paragraph(
        'The pipeline uses two GitHub APIs working together:'
    )
    doc.add_paragraph(
        'REST (GitHub Search API) discovers repos by language, stars, topics. '
        'It returns metadata — description, stars, language, topics, pushed_at, archived — for free '
        'in the search response. We get 100 repos per page, and scanning 1M candidates takes about 10,000 REST calls.',
        style='List Bullet'
    )
    doc.add_paragraph(
        'GraphQL (GitHub Data API) fetches the full details — README, dependency files, open issues — '
        'but only for repos that survive Tier 1 filtering. At 1 point per query instead of 4 REST calls, '
        'it\'s where the real efficiency gain lives.',
        style='List Bullet'
    )
    doc.add_paragraph(
        'REST handles discovery. GraphQL handles depth. Together they keep the cost low.',
        style='List Bullet'
    )

    doc.add_paragraph('')

    doc.add_heading('Test Method', level=2)
    doc.add_paragraph(
        'We ran GraphQL queries on 10 real GitHub repositories across different languages '
        '(Python, JavaScript, Go, Rust, Java, PHP, TypeScript, C) and measured the actual '
        'cost returned by GitHub\'s rateLimit field.'
    )

    doc.add_heading('Test Results (10 Repos)', level=2)
    table = doc.add_table(rows=12, cols=5)
    table.style = 'Light Grid Accent 1'
    table.alignment = WD_TABLE_ALIGNMENT.CENTER

    headers = ['Repository', 'Language', 'Stars', 'Cost (pts)', 'Has README/Deps']
    for i, h in enumerate(headers):
        cell = table.rows[0].cells[i]
        cell.text = h
        for paragraph in cell.paragraphs:
            for run in paragraph.runs:
                run.bold = True

    repos = [
        ('pallets/flask', 'Python', '74,740', '1', 'Yes / Yes'),
        ('react/react', 'JavaScript', '250,457', '1', 'Yes / Yes'),
        ('golang/go', 'Go', '138,830', '1', 'Yes / No'),
        ('rust-lang/rust', 'Rust', '118,909', '1', 'Yes / Yes'),
        ('spring-projects/spring-boot', 'Java', '81,433', '1', 'No / Yes'),
        ('laravel/laravel', 'PHP', '84,961', '1', 'Yes / Yes'),
        ('microsoft/TypeScript', 'TypeScript', '111,057', '1', 'Yes / Yes'),
        ('django/django', 'Python', '91,065', '1', 'No / Yes'),
        ('vercel/next.js', 'JavaScript', '142,318', '1', 'No / Yes'),
        ('torvalds/linux', 'C', '249,087', '1', 'No / Yes'),
    ]

    for row_idx, (name, lang, stars, cost, deps) in enumerate(repos, 1):
        table.rows[row_idx].cells[0].text = name
        table.rows[row_idx].cells[1].text = lang
        table.rows[row_idx].cells[2].text = stars
        table.rows[row_idx].cells[3].text = cost
        table.rows[row_idx].cells[4].text = deps

    table.rows[11].cells[0].text = 'TOTAL (10 queries)'
    table.rows[11].cells[3].text = '10'
    for cell in table.rows[11].cells:
        for paragraph in cell.paragraphs:
            for run in paragraph.runs:
                run.bold = True

    doc.add_paragraph('')

    doc.add_heading('Pipeline Visualization', level=2)
    chart_buf = create_chart()
    doc.add_picture(chart_buf, width=Inches(6.5))
    last_paragraph = doc.paragraphs[-1]
    last_paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER

    doc.add_paragraph('')

    doc.add_heading('Throughput Math (Verified)', level=2)

    math_table = doc.add_table(rows=6, cols=3)
    math_table.style = 'Light Grid Accent 1'
    math_table.alignment = WD_TABLE_ALIGNMENT.CENTER

    math_headers = ['Metric', 'REST (old 4-call)', 'GraphQL (new 1-call)']
    for i, h in enumerate(math_headers):
        cell = math_table.rows[0].cells[i]
        cell.text = h
        for paragraph in cell.paragraphs:
            for run in paragraph.runs:
                run.bold = True

    math_data = [
        ('Points per repo', '4', '1 (measured)'),
        ('Repos per hour', '1,250', '5,000'),
        ('Hours for 1M repos', '800', '200'),
        ('Days for 1M repos', '33.3', '8.3'),
        ('With heuristic filter', '—', 'To be measured'),
    ]

    for row_idx, (metric, rest, gql) in enumerate(math_data, 1):
        math_table.rows[row_idx].cells[0].text = metric
        math_table.rows[row_idx].cells[1].text = rest
        math_table.rows[row_idx].cells[2].text = gql

    doc.add_paragraph('')

    doc.add_heading('Query Optimization', level=2)
    doc.add_paragraph(
        'The original query requested all 8 dependency file types plus topics and full issue labels — '
        'estimated at 35-40 points per query. Actual measurements showed this was wrong. '
        'GitHub charges a flat 1 point for small queries.'
    )
    doc.add_paragraph(
        'We still optimize the query: smaller responses are faster to parse, fewer fields mean '
        'less chance of hitting complexity limits at scale, and language-conditional deps mean '
        'each query requests only 1-2 files instead of 8.'
    )

    optimizations = [
        'Topics removed — already available from Tier 1 search metadata (free)',
        'Issues reduced from first:15 with labels to first:3 without labels',
        'Dependency files are language-conditional (Python: requirements.txt + pyproject.toml, '
        'JavaScript: package.json, Go: go.mod, etc.)',
    ]

    for opt in optimizations:
        doc.add_paragraph(opt, style='List Bullet')

    doc.add_paragraph('')

    doc.add_heading('Tier 1 Heuristic Filter (on REST search metadata)', level=2)
    doc.add_paragraph(
        'Runs on the GitHub Search API response before any GraphQL call. '
        'Only hard rejects based on repo state — no star counts, no content filtering, '
        'no educational material filtering. The LLM decides what\'s useful.'
    )

    t1_table = doc.add_table(rows=6, cols=2)
    t1_table.style = 'Light Grid Accent 1'
    t1_table.alignment = WD_TABLE_ALIGNMENT.CENTER

    t1_headers = ['Signal', 'Why']
    for i, h in enumerate(t1_headers):
        cell = t1_table.rows[0].cells[i]
        cell.text = h
        for paragraph in cell.paragraphs:
            for run in paragraph.runs:
                run.bold = True

    t1_data = [
        ('isArchived == true', 'GitHub says it\'s archived — maintainer intentionally shelved it'),
        ('isFork == true', 'Duplicate, not the original'),
        ('Description says "deprecated"', 'Explicitly says it\'s done'),
        ('Description says "no longer maintained"', 'Maintainer said so'),
        ('Description says "archived"', 'Same as isArchived'),
    ]

    for row_idx, (signal, why) in enumerate(t1_data, 1):
        t1_table.rows[row_idx].cells[0].text = signal
        t1_table.rows[row_idx].cells[1].text = why

    doc.add_paragraph('')

    doc.add_heading('Tier 2 Heuristic Filter (on GraphQL response)', level=2)
    doc.add_paragraph(
        'Runs on the GraphQL response, after fetch, on survivors only. '
        'Combines hard rejects with soft signals — 3 or more soft signals across both tiers means rejection.'
    )

    t2_table = doc.add_table(rows=6, cols=3)
    t2_table.style = 'Light Grid Accent 1'
    t2_table.alignment = WD_TABLE_ALIGNMENT.CENTER

    t2_headers = ['Signal', 'Type', 'Why']
    for i, h in enumerate(t2_headers):
        cell = t2_table.rows[0].cells[i]
        cell.text = h
        for paragraph in cell.paragraphs:
            for run in paragraph.runs:
                run.bold = True

    t2_data = [
        ('README starts with "deprecated"', 'Hard reject', 'Maintainer says it\'s done'),
        ('README starts with "no longer maintained"', 'Hard reject', 'Maintainer said so'),
        ('README starts with "archived"', 'Hard reject', 'Same as isArchived'),
        ('README < 100 characters', 'Soft (+1)', 'Almost no documentation'),
        ('No dependency files found', 'Soft (+1)', 'Might be a script, not a project'),
    ]

    for row_idx, (signal, sig_type, why) in enumerate(t2_data, 1):
        t2_table.rows[row_idx].cells[0].text = signal
        t2_table.rows[row_idx].cells[1].text = sig_type
        t2_table.rows[row_idx].cells[2].text = why

    doc.add_paragraph('')

    doc.add_heading('Soft Signal Rules', level=2)
    doc.add_paragraph(
        'Tier 1 and Tier 2 soft signals share one counter. A repo with 3 or more soft signals '
        'across both tiers is rejected. Under 3 soft signals passes to the LLM for final judgment.'
    )
    doc.add_paragraph(
        'Survival rates through each tier are not predicted — they will be measured on a sample '
        'of 200+ repos and reported honestly.'
    )

    doc.add_paragraph('')

    doc.add_heading('Conclusion', level=2)
    doc.add_paragraph(
        'At 1 point per GraphQL query, we can fetch 5,000 repos per hour — 4x the throughput '
        'of the old 4-REST-call approach. Combined with the two-tier heuristic filter that eliminates '
        'repos based on their state before any GraphQL call, the pipeline avoids wasting fetches '
        'on repos that are obviously dead.'
    )
    doc.add_paragraph(
        'This approach is safe (no scraping, no ToS violation), reliable (versioned API contract), '
        'and cost-effective (stays within the free 5,000 points/hour limit). '
        'Survival rates and end-to-end throughput will be measured on real data, not estimated.'
    )

    doc.add_paragraph('')
    p = doc.add_paragraph()
    run = p.add_run('Test date: 2026-09-15 | Platform: Necromancer | Verified: 10 repos, 1 point each')
    run.font.size = Pt(8)
    run.font.color.rgb = RGBColor(128, 128, 128)
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER

    doc.save(str(OUTPUT))
    print(f"Saved to {OUTPUT}")


if __name__ == "__main__":
    create_doc()
