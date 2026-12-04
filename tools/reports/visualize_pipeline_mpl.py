#!/usr/bin/env python3
"""
Pipeline Flow Visualization — matplotlib + networkx
Generates: pipeline_flow.png, pipeline_flow.svg
"""
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import networkx as nx
from pathlib import Path

OUT_DIR = Path(__file__).parent / "docs" / "visualizations"
OUT_DIR.mkdir(parents=True, exist_ok=True)

# Define pipeline stages with colors
stages = [
    ("GitHub REST\nSearch API", "#58a6ff", "discovery"),
    ("Tier 1 Filter\n(REST metadata)", "#3fb950", "filter"),
    ("GraphQL Fetch\n(1 pt/query)", "#f0883e", "fetch"),
    ("Tier 2 Filter\n(GraphQL response)", "#3fb950", "filter"),
    ("LLM Classify\n(Nemotron/Groq)", "#a371f7", "classify"),
    ("Store in DB\n+ Embed", "#58a6ff", "store"),
    ("Vector Search\n(ChromaDB)", "#58a6ff", "search"),
    ("Search CLI /\nFeed Generator", "#a371f7", "serve"),
]

edges = [
    (0, 1), (1, 2), (2, 3), (3, 4), (4, 5), (5, 6), (6, 7)
]

# Build graph
G = nx.DiGraph()
for i, (label, color, stage_type) in enumerate(stages):
    G.add_node(i, label=label, color=color, stage_type=stage_type)
for u, v in edges:
    G.add_edge(u, v)

# Layout: left-to-right
pos = {i: (i * 2.5, 0) for i in range(len(stages))}

# Plot
fig, ax = plt.subplots(figsize=(16, 4))
fig.patch.set_facecolor('#0d1117')
ax.set_facecolor('#0d1117')

# Draw nodes
for i, (label, color, stage_type) in enumerate(stages):
    x, y = pos[i]
    # Node shape by type
    if stage_type == "filter":
        # Diamond for filters
        diamond = plt.Polygon([
            (x, y + 0.6), (x + 1.1, y), (x, y - 0.6), (x - 1.1, y)
        ], facecolor=color, edgecolor='white', linewidth=2, alpha=0.9)
        ax.add_patch(diamond)
    elif stage_type == "fetch":
        # Hexagon for fetch
        import numpy as np
        angles = np.linspace(0, 2*np.pi, 7)[:-1]
        hex_verts = [(x + 1.2*np.cos(a), y + 0.7*np.sin(a)) for a in angles]
        hexagon = plt.Polygon(hex_verts, facecolor=color, edgecolor='white', linewidth=2, alpha=0.9)
        ax.add_patch(hexagon)
    else:
        # Rounded rectangle for others
        from matplotlib.patches import FancyBboxPatch
        rect = FancyBboxPatch(
            (x - 1.2, y - 0.5), 2.4, 1.0,
            boxstyle="round,pad=0.05,rounding_size=0.15",
            facecolor=color, edgecolor='white', linewidth=2, alpha=0.9
        )
        ax.add_patch(rect)
    
    # Label
    ax.text(x, y, label, ha='center', va='center', fontsize=9,
            color='white', fontweight='bold', fontfamily='monospace', wrap=True)

# Draw edges with arrows
for u, v in edges:
    x1, y1 = pos[u]
    x2, y2 = pos[v]
    # Arrow from right of u to left of v
    start_x = x1 + (1.2 if stages[u][2] != "filter" and stages[u][2] != "fetch" else 1.1)
    end_x = x2 - (1.2 if stages[v][2] != "filter" and stages[v][2] != "fetch" else 1.1)
    ax.annotate('', xy=(end_x, 0), xytext=(start_x, 0),
                arrowprops=dict(arrowstyle='->', color='#8b949e', lw=2.5, shrinkA=5, shrinkB=5))

# Stage group labels
group_labels = [
    (0, 1, "DISCOVERY", "#58a6ff"),
    (2, 3, "ENRICHMENT", "#f0883e"),
    (4, 4, "CLASSIFICATION", "#a371f7"),
    (5, 7, "SERVING", "#58a6ff"),
]
for start, end, label, color in group_labels:
    x_start = pos[start][0] - 1.5
    x_end = pos[end][0] + 1.5
    mid_x = (x_start + x_end) / 2
    ax.text(mid_x, -1.6, label, ha='center', va='center', fontsize=8,
            color=color, fontweight='bold', fontfamily='monospace')
    # Group bracket
    ax.annotate('', xy=(x_start, -1.3), xytext=(x_end, -1.3),
                arrowprops=dict(arrowstyle='-[, widthB=2.0, lengthB=0.3', color=color, lw=2))

# Title
ax.text(8.75, 2.0, 'Necromancer Pipeline — Repo Discovery → Classification → Serving',
        ha='center', va='center', fontsize=14, color='#f0f6fc', fontweight='bold', fontfamily='monospace')

# Legend
from matplotlib.patches import Patch
legend_elements = [
    Patch(facecolor='#58a6ff', label='REST API / Vector DB'),
    Patch(facecolor='#f0883e', label='GraphQL Fetch (1 pt/query)'),
    Patch(facecolor='#3fb950', label='Heuristic Filter (free)'),
    Patch(facecolor='#a371f7', label='LLM Classification'),
]
ax.legend(handles=legend_elements, loc='upper center', bbox_to_anchor=(0.5, -0.15),
          ncol=4, fontsize=9, facecolor='#161b22', edgecolor='#30363d', labelcolor='#c9d1d9')

ax.set_xlim(-2, 19.5)
ax.set_ylim(-2.2, 2.5)
ax.axis('off')
plt.tight_layout()

# Save
for fmt in ['png', 'svg']:
    out_path = OUT_DIR / f"pipeline_flow.{fmt}"
    plt.savefig(out_path, format=fmt, dpi=200, bbox_inches='tight', facecolor='#0d1117', edgecolor='none')
    print(f"Saved: {out_path}")

plt.close()
print("Done!")