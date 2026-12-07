"""Stratified sampling of GitHub repositories.

The corpus is drawn cell by cell, where a cell is one language, one star
bucket and one last-push stratum. Each cell gets its own search with a
``pushed:`` range, so a project quiet for three years has as fair a chance as
one pushed yesterday. (The old sampler sorted by "recently updated", which put
every one of 5,040 repos inside the same five days.)

Inside a cell we never sort by recency. GitHub search returns at most 1,000
results per query, so a big cell is sliced into random ``created:`` windows;
each window is small enough to fit on a page or two, and picks are spread
over the windows in proportion to how many repos each holds.
"""
import math
import random
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Awaitable, Callable

#: Earliest creation date worth searching from (GitHub opened in 2008).
GITHUB_EPOCH = date(2007, 10, 1)

#: GitHub search hard limit.
SEARCH_CAP = 1000
PER_PAGE = 100

#: Aim for windows holding about this many repos, so one page covers most.
WINDOW_TARGET = 80

#: Search syntax spells a few languages differently from their display name.
#: This is a spelling table, not a list of supported languages: any other
#: language name is passed through as it is.
_SEARCH_SPELLING = {"C#": "csharp", "C++": "cpp", "F#": "fsharp", "Objective-C++": "objective-c++"}

SearchFn = Callable[[str, int], Awaitable[dict]]  # (query, page) -> search JSON


def language_qualifier(language: str) -> str:
    name = _SEARCH_SPELLING.get(language, language)
    return f'language:"{name}"' if " " in name else f"language:{name}"


@dataclass(frozen=True)
class Cell:
    language: str
    stars_lo: int
    stars_hi: int
    stratum: str
    newest_days: int
    oldest_days: int | None
    top_bucket: bool = False  # the highest bucket keeps its upper bound inclusive

    @property
    def label(self) -> str:
        """Stored in repos.sample_stratum, e.g. "Python|50..200|quiet"."""
        return f"{self.language}|{self.stars_lo}..{self.stars_hi}|{self.stratum}"

    def pushed_range(self, today: date) -> tuple[date | None, date]:
        """(oldest allowed push or None, newest allowed push), both inclusive.

        Neighbouring strata share a boundary in the settings ("0:90", "90:365"),
        so every stratum but the newest stops one day short to avoid overlap.
        """
        newest = today - timedelta(days=self.newest_days)
        if self.newest_days > 0:
            newest -= timedelta(days=1)
        oldest = today - timedelta(days=self.oldest_days) if self.oldest_days is not None else None
        return oldest, newest

    def query(self, today: date, created: tuple[date, date] | None = None) -> str:
        hi = self.stars_hi if self.top_bucket else self.stars_hi - 1
        oldest, newest = self.pushed_range(today)
        pushed = f"pushed:{oldest.isoformat()}..{newest.isoformat()}" if oldest else f"pushed:<={newest.isoformat()}"
        parts = [language_qualifier(self.language), f"stars:{self.stars_lo}..{hi}", pushed,
                 "fork:false", "archived:false"]
        if created:
            parts.append(f"created:{created[0].isoformat()}..{created[1].isoformat()}")
        return " ".join(parts)


def build_cells(languages: list[str], buckets: list[tuple[int, int]],
                strata: list[tuple[str, int, int | None]], wanted: list[str] | None = None) -> list[Cell]:
    """Every (language, bucket, stratum) cell, strata filtered to ``wanted`` if given."""
    top = max((hi for _, hi in buckets), default=None)
    chosen = [s for s in strata if not wanted or s[0] in wanted]
    return [
        Cell(lang, lo, hi, name, newest, oldest, top_bucket=(hi == top))
        for lang in languages
        for name, newest, oldest in chosen
        for lo, hi in buckets
    ]


def allocate(counts: list[int], total: int) -> list[int]:
    """Split ``total`` picks over windows in proportion to ``counts`` (largest remainder)."""
    weight = sum(counts)
    if weight <= 0 or total <= 0:
        return [0] * len(counts)
    exact = [total * c / weight for c in counts]
    out = [int(x) for x in exact]
    order = sorted(range(len(counts)), key=lambda i: exact[i] - out[i], reverse=True)
    for i in order[: total - sum(out)]:
        out[i] += 1
    return out


@dataclass
class CellDraw:
    candidates: list[dict]   # search items in the order to try them
    total: int               # repos GitHub says the cell holds
    searches: int            # search calls spent


async def sample_cell(search: SearchFn, cell: Cell, want: int, rng: random.Random, today: date,
                      exclude: set[int] | None = None, max_windows: int | None = None) -> CellDraw:
    """Draw up to ``want`` candidates from one cell without a recency sort.

    Returns more than ``want`` when it can (about twice as many), so the
    caller has spares for repos that fail to fetch.
    """
    exclude = exclude or set()
    goal = max(want * 2, want + 3)
    searches = 0

    def fresh(items: list[dict]) -> list[dict]:
        return [it for it in items if it.get("id") not in exclude and not it.get("fork")]

    first = await search(cell.query(today), 1)
    searches += 1
    total = int(first.get("total_count") or 0)
    if total == 0 or want <= 0:
        return CellDraw([], total, searches)

    if total <= SEARCH_CAP:
        # Everything is reachable: read random pages until we have enough.
        pages = list(range(1, math.ceil(total / PER_PAGE) + 1))
        rng.shuffle(pages)
        pool: dict[int, dict] = {}
        for page in pages:
            items = first.get("items", []) if page == 1 else (await search(cell.query(today), page)).get("items", [])
            if page != 1:
                searches += 1
            for it in fresh(items):
                pool[it["id"]] = it
            if len(pool) >= goal * 2 or len(pool) >= total:
                break
        picked = list(pool.values())
        rng.shuffle(picked)
        return CellDraw(picked[:goal], total, searches)

    # Too big to page through: slice by creation date at random.
    oldest_push, newest_push = cell.pushed_range(today)
    span_end = newest_push  # a repo cannot be created after its last push
    span_days = max((span_end - GITHUB_EPOCH).days, 1)
    window_days = max(1, round(span_days * WINDOW_TARGET / total))
    n_windows = max_windows or min(6, max(2, math.ceil(want / 4) + 1))

    windows: list[tuple[int, list[dict]]] = []
    tries = 0
    while len(windows) < n_windows and tries < n_windows * 3:
        tries += 1
        start = GITHUB_EPOCH + timedelta(days=rng.randrange(0, max(span_days - window_days, 1)))
        end = min(start + timedelta(days=window_days - 1), span_end)
        q = cell.query(today, created=(start, end))
        res = await search(q, 1)
        searches += 1
        count = int(res.get("total_count") or 0)
        if count == 0:
            continue
        items = res.get("items", [])
        if count > 3 * PER_PAGE:
            # Dense window: take a random page rather than always the head.
            page = rng.randint(1, min(SEARCH_CAP, count) // PER_PAGE)
            if page > 1:
                items = (await search(q, page)).get("items", [])
                searches += 1
        windows.append((count, fresh(items)))

    shares = allocate([c for c, _ in windows], goal)
    picked: list[dict] = []
    seen: set[int] = set()
    for (count, items), share in zip(windows, shares):
        chosen = rng.sample(items, min(share, len(items)))
        for it in chosen:
            if it["id"] not in seen:
                seen.add(it["id"])
                picked.append(it)
    rng.shuffle(picked)
    return CellDraw(picked, total, searches)
