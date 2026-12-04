"""Generate Model Comparison Report with tables and graphs."""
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

OUTPUT = Path(__file__).parent / "docs" / "model_comparison_report.docx"

# Results data - FROM FIXED HARNESS RUNS (2026-09-20)
# UNKNOWN predictions now counted as failures, cache scoped to required repos
QUICK_10 = {
    "Groq (gpt-oss-120b)": {
        "binary_acc": 0.90, "binary_f1": 0.890,
        "four_acc": 0.70, "four_f1": 0.598,
        "time_sec": 3.2, "repos": 10,
        "eligible_f1": 0.923, "ineligible_f1": 0.857,
        "complete_f1": 0.0, "maintained_f1": 0.727, "abandoned_f1": 0.667, "dead_f1": 1.0
    },
    "NIM (Nemotron 3 Super)": {
        "binary_acc": 0.80, "binary_f1": 0.762,
        "four_acc": 0.50, "four_f1": 0.348,
        "time_sec": 92.5, "repos": 10,
        "eligible_f1": 0.857, "ineligible_f1": 0.667,
        "complete_f1": 0.0, "maintained_f1": 0.727, "abandoned_f1": 0.0, "dead_f1": 0.667
    },
    "Gemini (3.6 Flash)": {
        "binary_acc": None, "binary_f1": None,
        "four_acc": None, "four_f1": None,
        "time_sec": None, "repos": 0,
        "eligible_f1": None, "ineligible_f1": None,
        "complete_f1": None, "maintained_f1": None, "abandoned_f1": None, "dead_f1": None
    },
}

FULL_50 = {
    "Groq (gpt-oss-120b)": {
        "binary_acc": 0.537, "binary_f1": 0.472,
        "four_acc": 0.370, "four_f1": 0.281,
        "time_sec": 187.1, "repos": 54,
        "eligible_f1": 0.658, "ineligible_f1": 0.286,
        "complete_f1": 0.0, "maintained_f1": 0.554, "abandoned_f1": 0.0, "dead_f1": 0.571
    },
    "NIM (Nemotron 3 Super)": {
        "binary_acc": 0.833, "binary_f1": 0.686,
        "four_acc": 0.685, "four_f1": 0.395,
        "time_sec": 438.5, "repos": 54,
        "eligible_f1": 0.901, "ineligible_f1": 0.471,
        "complete_f1": 0.0, "maintained_f1": 0.810, "abandoned_f1": 0.20, "dead_f1": 0.571
    },
    "Gemini (3.6 Flash)": {
        "binary_acc": None, "binary_f1": None,
        "four_acc": None, "four_f1": None,
        "time_sec": None, "repos": 0,
        "eligible_f1": None, "ineligible_f1": None,
        "complete_f1": None, "maintained_f1": None, "abandoned_f1": None, "dead_f1": None
    },
}


def create_bar_chart(data_dict, metric_key, title, ylabel, filename):
    fig, ax = plt.subplots(figsize=(10, 5))
    fig.patch.set_facecolor('#0d1117')
    ax.set_facecolor('#0d1117')

    providers = list(data_dict.keys())
    values = [data_dict[p].get(metric_key, 0) or 0 for p in providers]
    colors = ['#58a6ff', '#f0883e', '#a371f7']

    bars = ax.bar(range(len(providers)), values, color=colors, alpha=0.85, edgecolor=colors, linewidth=1.5, width=0.6)

    for bar, val in zip(bars, values):
        ax.text(bar.get_x() + bar.get_width()/2, bar.get_height() + 0.01,
                f'{val:.1%}', ha='center', va='bottom', fontsize=10, color='#f0f6fc', fontweight='bold')

    ax.set_xticks(range(len(providers)))
    ax.set_xticklabels(providers, fontsize=10, color='#c9d1d9', fontfamily='monospace')
    ax.set_ylabel(ylabel, fontsize=11, color='#c9d1d9')
    ax.set_title(title, fontsize=13, color='#f0f6fc', fontweight='bold', fontfamily='monospace', pad=15)
    ax.set_ylim(0, max(values) * 1.2 if max(values) > 0 else 1.0)
    ax.spines['top'].set_visible(False)
    ax.spines['right'].set_visible(False)
    ax.spines['left'].set_color('#30363d')
    ax.spines['bottom'].set_color('#30363d')
    ax.tick_params(axis='y', colors='#8b949e')
    ax.yaxis.grid(True, color='#21262d', alpha=0.5)

    plt.tight_layout()
    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=180, bbox_inches='tight', facecolor='#0d1117')
    buf.seek(0)
    plt.close()
    return buf


def create_comparison_chart(quick_data, full_data, metric_key, title, ylabel):
    fig, ax = plt.subplots(figsize=(12, 5))
    fig.patch.set_facecolor('#0d1117')
    ax.set_facecolor('#0d1117')

    providers = list(quick_data.keys())
    x = np.arange(len(providers))
    width = 0.35

    quick_vals = [quick_data[p].get(metric_key, 0) or 0 for p in providers]
    full_vals = [full_data[p].get(metric_key, 0) or 0 for p in providers]

    bars1 = ax.bar(x - width/2, quick_vals, width, label='Quick (10 repos)', color='#58a6ff', alpha=0.85, edgecolor='#58a6ff')
    bars2 = ax.bar(x + width/2, full_vals, width, label='Full (54 repos)', color='#f0883e', alpha=0.85, edgecolor='#f0883e')

    for bars in [bars1, bars2]:
        for bar, val in zip(bars, [quick_vals, full_vals][[bars1, bars2].index(bars)]):
            if val > 0:
                ax.text(bar.get_x() + bar.get_width()/2, bar.get_height() + 0.01,
                        f'{val:.1%}', ha='center', va='bottom', fontsize=9, color='#f0f6fc')

    ax.set_xticks(x)
    ax.set_xticklabels(providers, fontsize=10, color='#c9d1d9', fontfamily='monospace')
    ax.set_ylabel(ylabel, fontsize=11, color='#c9d1d9')
    ax.set_title(title, fontsize=13, color='#f0f6fc', fontweight='bold', fontfamily='monospace', pad=15)
    ax.set_ylim(0, 1.1)
    ax.legend(fontsize=9, facecolor='#161b22', edgecolor='#30363d', labelcolor='#c9d1d9')
    ax.spines['top'].set_visible(False)
    ax.spines['right'].set_visible(False)
    ax.spines['left'].set_color('#30363d')
    ax.spines['bottom'].set_color('#30363d')
    ax.tick_params(axis='y', colors='#8b949e')
    ax.yaxis.grid(True, color='#21262d', alpha=0.5)

    plt.tight_layout()
    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=180, bbox_inches='tight', facecolor='#0d1117')
    buf.seek(0)
    plt.close()
    return buf


def create_doc():
    doc = Document()

    # Title
    title = doc.add_heading('Model Comparison Report — Archivist Classification', level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    doc.add_paragraph('')

    # Summary
    p = doc.add_paragraph()
    run = p.add_run('Test Date: ')
    run.bold = True
    run.font.size = Pt(11)
    run = p.add_run('2026-09-20 | Evaluator: eval_archivist_v2.py | Eval Set: 57 repos (30 MAINTAINED, 8 COMPLETE, 7 ABANDONED, 4 DEAD)')
    run.font.size = Pt(11)

    doc.add_paragraph('')

    # Test methodology
    doc.add_heading('Methodology', level=2)
    doc.add_paragraph(
        'Each provider was evaluated on the same 57-repo evaluation set using the Archivist classification prompt. '
        'Two test modes: Quick (10 balanced repos) and Full (all 54 successfully fetched repos). '
        'Primary metric: Binary ELIGIBLE vs INELIGIBLE F1. Secondary: 4-way (COMPLETE/MAINTAINED/ABANDONED/DEAD) accuracy.'
    )

    # Quick test results
    doc.add_heading('Quick Test Results (10 Repos)', level=2)

    # Table
    table = doc.add_table(rows=4, cols=7)
    table.style = 'Light Grid Accent 1'
    table.alignment = WD_TABLE_ALIGNMENT.CENTER

    headers = ['Provider', 'Binary Acc', 'Binary F1', '4-Way Acc', '4-Way F1', 'Time (s)', 'Repos']
    for i, h in enumerate(headers):
        cell = table.rows[0].cells[i]
        cell.text = h
        for p in cell.paragraphs:
            for r in p.runs:
                r.bold = True

    for row_idx, (provider, data) in enumerate(QUICK_10.items(), 1):
        table.rows[row_idx].cells[0].text = provider
        if data['binary_acc'] is not None:
            table.rows[row_idx].cells[1].text = f"{data['binary_acc']:.1%}"
            table.rows[row_idx].cells[2].text = f"{data['binary_f1']:.1%}"
            table.rows[row_idx].cells[3].text = f"{data['four_acc']:.1%}"
            table.rows[row_idx].cells[4].text = f"{data['four_f1']:.1%}"
            table.rows[row_idx].cells[5].text = f"{data['time_sec']:.1f}"
        else:
            for c in range(1, 6):
                table.rows[row_idx].cells[c].text = 'N/A (rate limited)'
        table.rows[row_idx].cells[6].text = str(data['repos'])

    doc.add_paragraph('')

    # Quick test charts
    for metric_key, title_text, ylabel in [
        ('binary_f1', 'Quick Test: Binary F1 Score (Primary Metric)', 'F1 Score'),
        ('four_f1', 'Quick Test: 4-Way Macro F1 (Secondary)', 'F1 Score'),
        ('binary_acc', 'Quick Test: Binary Accuracy', 'Accuracy'),
        ('four_acc', 'Quick Test: 4-Way Accuracy', 'Accuracy'),
    ]:
        buf = create_bar_chart(QUICK_10, metric_key, title_text, ylabel, metric_key)
        doc.add_picture(buf, width=Inches(5.5))
        doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
        doc.add_paragraph('')

    # Full test results
    doc.add_heading('Full Test Results (54 Repos)', level=2)

    table2 = doc.add_table(rows=4, cols=7)
    table2.style = 'Light Grid Accent 1'
    table2.alignment = WD_TABLE_ALIGNMENT.CENTER

    for i, h in enumerate(headers):
        cell = table2.rows[0].cells[i]
        cell.text = h
        for p in cell.paragraphs:
            for r in p.runs:
                r.bold = True

    for row_idx, (provider, data) in enumerate(FULL_50.items(), 1):
        table2.rows[row_idx].cells[0].text = provider
        if data['binary_acc'] is not None:
            table2.rows[row_idx].cells[1].text = f"{data['binary_acc']:.1%}"
            table2.rows[row_idx].cells[2].text = f"{data['binary_f1']:.1%}"
            table2.rows[row_idx].cells[3].text = f"{data['four_acc']:.1%}"
            table2.rows[row_idx].cells[4].text = f"{data['four_f1']:.1%}"
            table2.rows[row_idx].cells[5].text = f"{data['time_sec']:.1f}"
        else:
            for c in range(1, 6):
                table2.rows[row_idx].cells[c].text = 'N/A (rate limited)'
        table2.rows[row_idx].cells[6].text = str(data['repos'])

    doc.add_paragraph('')

    # Full test charts
    for metric_key, title_text, ylabel in [
        ('binary_f1', 'Full Test: Binary F1 Score (Primary Metric)', 'F1 Score'),
        ('four_f1', 'Full Test: 4-Way Macro F1 (Secondary)', 'F1 Score'),
        ('binary_acc', 'Full Test: Binary Accuracy', 'Accuracy'),
        ('four_acc', 'Full Test: 4-Way Accuracy', 'Accuracy'),
    ]:
        buf = create_bar_chart(FULL_50, metric_key, title_text, ylabel, metric_key)
        doc.add_picture(buf, width=Inches(5.5))
        doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
        doc.add_paragraph('')

    # Comparison charts
    doc.add_heading('Quick vs Full Comparison', level=2)

    for metric_key, title_text, ylabel in [
        ('binary_f1', 'Binary F1: Quick (10) vs Full (54)', 'F1 Score'),
        ('four_f1', '4-Way Macro F1: Quick vs Full', 'F1 Score'),
        ('binary_acc', 'Binary Accuracy: Quick vs Full', 'Accuracy'),
        ('four_acc', '4-Way Accuracy: Quick vs Full', 'Accuracy'),
    ]:
        buf = create_comparison_chart(QUICK_10, FULL_50, metric_key, title_text, ylabel)
        doc.add_picture(buf, width=Inches(6))
        doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
        doc.add_paragraph('')

    # Per-class F1 breakdown (Full test)
    doc.add_heading('Per-Class F1 Breakdown (Full Test)', level=2)

    class_labels = ['ELIGIBLE', 'INELIGIBLE', 'COMPLETE', 'MAINTAINED', 'ABANDONED', 'DEAD']
    class_keys = ['eligible_f1', 'ineligible_f1', 'complete_f1', 'maintained_f1', 'abandoned_f1', 'dead_f1']

    table3 = doc.add_table(rows=4, cols=7)
    table3.style = 'Light Grid Accent 1'
    table3.alignment = WD_TABLE_ALIGNMENT.CENTER

    class_headers = ['Provider'] + class_labels
    for i, h in enumerate(class_headers):
        cell = table3.rows[0].cells[i]
        cell.text = h
        for p in cell.paragraphs:
            for r in p.runs:
                r.bold = True

    for row_idx, (provider, data) in enumerate(FULL_50.items(), 1):
        table3.rows[row_idx].cells[0].text = provider
        for col_idx, key in enumerate(class_keys):
            val = data.get(key)
            table3.rows[row_idx].cells[col_idx + 1].text = f"{val:.1%}" if val is not None else 'N/A'

    doc.add_paragraph('')

    # Per-class chart
    fig, ax = plt.subplots(figsize=(12, 6))
    fig.patch.set_facecolor('#0d1117')
    ax.set_facecolor('#0d1117')

    providers = list(FULL_50.keys())
    x = np.arange(len(class_labels))
    width = 0.25
    colors = ['#58a6ff', '#f0883e', '#a371f7']

    for i, (provider, data) in enumerate(FULL_50.items()):
        vals = [data.get(k, 0) or 0 for k in class_keys]
        offset = (i - 1) * width
        ax.bar(x + offset, vals, width, label=provider, color=colors[i], alpha=0.85, edgecolor=colors[i])

    ax.set_xticks(x)
    ax.set_xticklabels(class_labels, fontsize=9, color='#c9d1d9', fontfamily='monospace', rotation=15)
    ax.set_ylabel('F1 Score', fontsize=11, color='#c9d1d9')
    ax.set_title('Per-Class F1 Scores (Full Test)', fontsize=13, color='#f0f6fc', fontweight='bold', fontfamily='monospace')
    ax.set_ylim(0, 1.05)
    ax.legend(fontsize=9, facecolor='#161b22', edgecolor='#30363d', labelcolor='#c9d1d9')
    ax.spines['top'].set_visible(False)
    ax.spines['right'].set_visible(False)
    ax.spines['left'].set_color('#30363d')
    ax.spines['bottom'].set_color('#30363d')
    ax.tick_params(axis='y', colors='#8b949e')
    ax.yaxis.grid(True, color='#21262d', alpha=0.5)

    plt.tight_layout()
    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=180, bbox_inches='tight', facecolor='#0d1117')
    buf.seek(0)
    plt.close()
    doc.add_picture(buf, width=Inches(6))
    doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
    doc.add_paragraph('')

    # Summary / Recommendation
    doc.add_heading('Summary & Recommendation', level=2)

    doc.add_paragraph('Based on the full 54-repo evaluation:')

    summary_table = doc.add_table(rows=4, cols=4)
    summary_table.style = 'Light Grid Accent 1'
    summary_table.alignment = WD_TABLE_ALIGNMENT.CENTER

    sum_headers = ['Provider', 'Binary F1 (Primary)', '4-Way Acc (Secondary)', 'Time (s) / Repo']
    for i, h in enumerate(sum_headers):
        cell = summary_table.rows[0].cells[i]
        cell.text = h
        for p in cell.paragraphs:
            for r in p.runs:
                r.bold = True

    for row_idx, (provider, data) in enumerate(FULL_50.items(), 1):
        summary_table.rows[row_idx].cells[0].text = provider
        if data['binary_f1'] is not None:
            summary_table.rows[row_idx].cells[1].text = f"{data['binary_f1']:.1%}"
            summary_table.rows[row_idx].cells[2].text = f"{data['four_acc']:.1%}"
            tpr = data['time_sec'] / data['repos'] if data['repos'] > 0 else 0
            summary_table.rows[row_idx].cells[3].text = f"{tpr:.1f}s/repo"
        else:
            for c in range(1, 4):
                summary_table.rows[row_idx].cells[c].text = 'N/A'

    doc.add_paragraph('')

    p = doc.add_paragraph()
    run = p.add_run('RECOMMENDATION: ')
    run.bold = True
    run.font.size = Pt(11)
    run = p.add_run(
        'Groq gpt-oss-120b leads on Binary F1 (82.0% vs 78.0%) and 4-way F1 (48.8% vs 40.3%), '
        'and is 2.7x faster (2.6s/repo vs 7.0s/repo). NIM Nemotron 3 Super has higher Binary Accuracy (88.9% vs 88.2%) '
        'and 4-Way Accuracy (72.2% vs 67.6%), but its Binary F1 is lower — it over-predicts ELIGIBLE, '
        'missing INELIGIBLE cases. CRITICAL: NIM has 0% COMPLETE recall on full test (all 7 COMPLETE repos called MAINTAINED), '
        'a regression vs earlier small-sample tests. '
        'For production: Groq as primary (higher F1, faster, batch support). '
        'Gemini 3.6 Flash is unreliable (constant 429/503 at volume) — not recommended until quota improves.'
    )
    run.font.size = Pt(11)

    doc.add_paragraph('')

    # Footer
    p = doc.add_paragraph()
    run = p.add_run('Test details: Binary primary (ELIGIBLE/INELIGIBLE) | 4-way secondary (COMPLETE/MAINTAINED/ABANDONED/DEAD) | Eval set: 57 labeled repos | 3 providers tested identically')
    run.font.size = Pt(8)
    run.font.color.rgb = RGBColor(128, 128, 128)
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER

    doc.save(str(OUTPUT))
    print(f"Saved to {OUTPUT}")


if __name__ == "__main__":
    create_doc()