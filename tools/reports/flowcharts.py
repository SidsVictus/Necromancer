"""Flowcharts for the build report, drawn with matplotlib.\n\n    python tools/reports/flowcharts.py <output folder>\n\nEach chart is described as boxes on a grid and arrows between them, so a\nchart can be changed by editing a list rather than by moving pixels.\n"""
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

INK = "#1F2A24"
LINE = "#5B6B62"
KINDS = {
    # kind: (fill, edge)
    "step": ("#FFFFFF", "#5B6B62"),
    "store": ("#EAF1EC", "#3F6B55"),
    "new": ("#FBF3E2", "#B8862F"),
    "out": ("#E9EEF6", "#44608F"),
    "wait": ("#F6ECEA", "#A4523F"),
    "note": ("#FFFFFF", "#FFFFFF"),
}
LEGEND = {
    "step": "Existed before",
    "new": "Built or rebuilt tonight",
    "store": "Stored data",
    "out": "What people see",
    "wait": "Waiting on you",
}


def draw(path, boxes, arrows, *, size, title=None, legend=("step", "new", "store", "out"), cell=(2.75, 1.3)):
    """boxes: {key: (col, row, text, kind[, width_cells])}; arrows: [(from, to[, label[, style]])]."""
    cw, ch = cell
    fig, ax = plt.subplots(figsize=size, dpi=200)
    ax.set_axis_off()
    geo = {}
    for key, spec in boxes.items():
        col, row, text, kind = spec[:4]
        span = spec[4] if len(spec) > 4 else 1
        w = cw * span - 0.5
        h = ch - 0.42
        x = col * cw
        y = -row * ch
        fill, edge = KINDS[kind]
        if kind != "note":
            ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.02,rounding_size=0.09",
                                        fc=fill, ec=edge, lw=1.3, zorder=2))
        ax.text(x + w / 2, y + h / 2, text, ha="center", va="center", fontsize=7.4 if kind != "note" else 7.2,
                color=INK if kind != "note" else LINE, zorder=3, linespacing=1.25,
                style="italic" if kind == "note" else "normal")
        geo[key] = (x, y, w, h)

    def anchor(key, side):
        x, y, w, h = geo[key]
        return {"l": (x, y + h / 2), "r": (x + w, y + h / 2), "t": (x + w / 2, y + h), "b": (x + w / 2, y)}[side]

    for arrow in arrows:
        a, b = arrow[0], arrow[1]
        label = arrow[2] if len(arrow) > 2 else None
        style = arrow[3] if len(arrow) > 3 else "solid"
        ax_, ay, aw, ah = geo[a]
        bx, by, bw, bh = geo[b]
        dx = (bx + bw / 2) - (ax_ + aw / 2)
        dy = (by + bh / 2) - (ay + ah / 2)
        if abs(dx) >= abs(dy) * 1.2:
            start, end = (anchor(a, "r"), anchor(b, "l")) if dx > 0 else (anchor(a, "l"), anchor(b, "r"))
        else:
            start, end = (anchor(a, "b"), anchor(b, "t")) if dy < 0 else (anchor(a, "t"), anchor(b, "b"))
        ax.add_patch(FancyArrowPatch(start, end, arrowstyle="-|>", mutation_scale=11, lw=1.2, color=LINE,
                                     linestyle="--" if style == "dashed" else "-", zorder=1,
                                     shrinkA=1.5, shrinkB=1.5))
        if label:
            # Sit the label beside the arrow, not on top of it.
            mx, my = (start[0] + end[0]) / 2, (start[1] + end[1]) / 2
            sideways = abs(end[0] - start[0]) >= abs(end[1] - start[1])
            lx, ly = (mx, my + 0.17) if sideways else (mx + 0.3, my)
            ax.text(lx, ly, label, fontsize=7.4, color=LINE, ha="center", va="center", zorder=4)

    xs = [g[0] for g in geo.values()] + [g[0] + g[2] for g in geo.values()]
    ys = [g[1] for g in geo.values()] + [g[1] + g[3] for g in geo.values()]
    pad = 0.35
    bottom = min(ys) - pad - (0.75 if legend else 0)
    ax.set_xlim(min(xs) - pad, max(xs) + pad)
    ax.set_ylim(bottom, max(ys) + pad + (0.5 if title else 0))
    if title:
        ax.text(min(xs), max(ys) + 0.38, title, fontsize=11, color=INK, weight="bold", ha="left", va="bottom")
    if legend:
        x = min(xs)
        y = min(ys) - 0.75
        for kind in legend:
            fill, edge = KINDS[kind]
            ax.add_patch(FancyBboxPatch((x, y), 0.34, 0.24, boxstyle="round,pad=0.01,rounding_size=0.05",
                                        fc=fill, ec=edge, lw=1.1))
            ax.text(x + 0.46, y + 0.12, LEGEND[kind], fontsize=7.6, color=LINE, va="center")
            x += 0.46 + 0.115 * len(LEGEND[kind]) + 0.5
    ax.set_aspect("equal")
    fig.savefig(path, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return path


def pipeline(out):
    # A snake: left to right, then right to left, so every arrow joins neighbours.
    boxes = {
        "gh": (0, 0, "GitHub", "step"),
        "sample": (1, 0, "Sampler\nlanguage × stars\n× last push", "new"),
        "evid": (2, 0, "Evidence\nissues, releases,\ncommits, file tree", "new"),
        "db": (3, 0, "Database\nprojects + who\ndecided what", "store"),
        "heur": (3, 1, "Heuristic\nonly the obvious", "new"),
        "arch": (2, 1, "Archivist\nbuilt, not run:\nmodels not chosen", "wait"),
        "embed": (1, 1, "Embeddings\ncleaned text,\nlocal model", "new"),
        "dom": (0, 1, "Domains\nfound from the data,\nnamed automatically", "new"),
        "score": (0, 2, "Craft score\nno stars in it", "new"),
        "feed": (1, 2, "Daily picks\nsix a day,\n180-day rule", "new"),
        "export": (2, 2, "Export\nsite data, RSS,\nsitemap", "new"),
        "search": (0, 3, "Search\nmeaning + keywords", "new"),
        "api": (1, 3, "API server", "new"),
        "site": (2, 3, "The site", "out"),
        "agents": (1, 4, "Coding agents\nand other clients", "out"),
    }
    arrows = [
        ("gh", "sample"), ("sample", "evid"), ("evid", "db"), ("db", "heur"),
        ("heur", "arch"), ("arch", "embed"), ("embed", "dom"), ("dom", "score"),
        ("score", "feed"), ("feed", "export"), ("export", "site"),
        ("search", "api"), ("api", "site"), ("api", "agents"),
    ]
    return draw(out / "pipeline.png", boxes, arrows, size=(8.6, 6.6), legend=("new", "store", "out", "wait"))


def contribution(out):
    boxes = {
        "sign": (0, 0, "Sign in\nwith GitHub", "new"),
        "find": (1, 0, "Find a project\nunder 5,000 stars", "new"),
        "mark": (2, 0, "Mark it\none of five labels", "new"),
        "pending": (3, 0, "Pending", "store"),
        "own": (2, 1, "Your own project\nneeds two looks", "new"),
        "look": (3, 1, "Second look\nsomeone else labels it\nwithout seeing yours", "new"),
        "confirmed": (2, 2, "Confirmed\ncounts toward medals,\nfills in the verdict", "out"),
        "agree": (3, 2, "Same side\nof the line?", "new"),
        "maint": (2, 3, "A maintainer decides\nafter five looks, or if a\nmodel already disagreed", "new"),
        "disputed": (3, 3, "Disputed\nmore looks until one\nside leads by two", "store"),
    }
    arrows = [
        ("sign", "find"), ("find", "mark"), ("mark", "pending"), ("pending", "look"),
        ("own", "look", None, "dashed"), ("look", "agree"),
        ("agree", "confirmed", "yes"), ("agree", "disputed", "no"), ("disputed", "maint"),
    ]
    return draw(out / "contribution.png", boxes, arrows, size=(8.6, 5.6), legend=("new", "store", "out"))


def site_modes(out):
    boxes = {
        "db": (0, 0, "Database", "store"),
        "export": (1, 0, "necromancer daily\nscore, pick, export", "new"),
        "files": (2, 0, "repos.js + pool.js\nfeed.xml, sitemap.xml", "store"),
        "static": (3, 0, "Static host\nGitHub Pages\nor any other", "out"),
        "serve": (0, 1, "necromancer serve\nAPI + the site in one", "new"),
        "api": (1, 1, "/api/search, /api/feed, /api/stats, /api/domains", "new", 2),
        "page": (3, 1, "The page\nstatic data first,\nAPI when it is set", "out"),
    }
    arrows = [("db", "export"), ("export", "files"), ("files", "static"), ("static", "page"),
              ("db", "serve"), ("serve", "api"), ("api", "page")]
    return draw(out / "site-modes.png", boxes, arrows, size=(8.6, 3.2), legend=("new", "store", "out"))


if __name__ == "__main__":
    target = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    target.mkdir(parents=True, exist_ok=True)
    for fn in (pipeline, contribution, site_modes):
        print(fn(target))
