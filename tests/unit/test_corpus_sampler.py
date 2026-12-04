"""Stratified sampler: cells, queries and the draw inside a cell (no network)."""
import asyncio
import json
import random
import re
from datetime import date

import httpx

from necromancer.github.client import GitHubClient
from necromancer.github.sampler import Cell, allocate, build_cells, language_qualifier, sample_cell

TODAY = date(2026, 12, 5)
BUCKETS = [(10, 50), (50, 200), (200, 1000), (1000, 5000)]
STRATA = [("fresh", 0, 90), ("recent", 90, 365), ("quiet", 365, 1095), ("dormant", 1095, None)]


class TestCells:
    def test_every_combination_once(self):
        cells = build_cells(["Python", "Zig"], BUCKETS, STRATA)
        assert len(cells) == 2 * 4 * 4
        assert len({c.label for c in cells}) == len(cells)

    def test_strata_filter(self):
        cells = build_cells(["Go"], BUCKETS, STRATA, ["quiet", "dormant"])
        assert {c.stratum for c in cells} == {"quiet", "dormant"}

    def test_label_format(self):
        assert build_cells(["Python"], [(50, 200)], [("quiet", 365, 1095)])[0].label == "Python|50..200|quiet"

    def test_star_buckets_do_not_overlap(self):
        cells = build_cells(["Go"], BUCKETS, [("fresh", 0, 90)])
        qs = [c.query(TODAY) for c in cells]
        assert "stars:10..49" in qs[0] and "stars:50..199" in qs[1] and "stars:1000..5000" in qs[3]

    def test_push_ranges_are_disjoint_and_cover_everything(self):
        cells = {c.stratum: c for c in build_cells(["Go"], [(10, 50)], STRATA)}
        assert "pushed:2026-09-06..2026-12-05" in cells["fresh"].query(TODAY)
        assert "pushed:2025-12-05..2026-09-05" in cells["recent"].query(TODAY)
        assert "pushed:2023-12-06..2025-12-04" in cells["quiet"].query(TODAY)
        assert "pushed:<=2023-12-05" in cells["dormant"].query(TODAY)

    def test_query_has_no_recency_and_excludes_forks(self):
        q = build_cells(["Rust"], [(10, 50)], STRATA)[0].query(TODAY)
        assert "fork:false" in q and "archived:false" in q and "sort" not in q

    def test_language_spelling(self):
        assert language_qualifier("C#") == "language:csharp"
        assert language_qualifier("C++") == "language:cpp"
        assert language_qualifier("Jupyter Notebook") == 'language:"Jupyter Notebook"'
        assert language_qualifier("Zig") == "language:Zig"


def test_allocate_is_proportional_and_exact():
    assert allocate([100, 300], 8) == [2, 6]
    assert sum(allocate([7, 1, 1], 5)) == 5
    assert allocate([0, 0], 4) == [0, 0]


class FakeSearch:
    """Answers like GitHub search: total_count plus one page of items."""

    def __init__(self, total: int, per_window: int | None = None):
        self.total = total
        self.per_window = per_window
        self.queries: list[tuple[str, int]] = []

    async def __call__(self, query: str, page: int) -> dict:
        self.queries.append((query, page))
        count = self.per_window if (self.per_window is not None and "created:" in query) else self.total
        start = (page - 1) * 100 + (hash(query) % 10_000) * 1000
        n = max(0, min(100, count - (page - 1) * 100))
        return {"total_count": count,
                "items": [{"id": start + i, "full_name": f"o{start + i}/r", "fork": False} for i in range(n)]}


def test_small_cell_reads_random_pages_and_returns_spares():
    search = FakeSearch(total=450)
    cell = build_cells(["Go"], [(10, 50)], STRATA)[0]
    draw = asyncio.run(sample_cell(search, cell, 10, random.Random(1), TODAY))
    assert draw.total == 450
    assert 10 <= len(draw.candidates) <= 23
    assert len({c["id"] for c in draw.candidates}) == len(draw.candidates)
    assert all("created:" not in q for q, _ in search.queries)


def test_big_cell_is_sliced_by_created_windows():
    search = FakeSearch(total=250_000, per_window=60)
    cell = build_cells(["Python"], [(10, 50)], STRATA, ["dormant"])[0]
    draw = asyncio.run(sample_cell(search, cell, 10, random.Random(7), TODAY))
    windows = [q for q, _ in search.queries if "created:" in q]
    assert len(windows) >= 2
    starts = {re.search(r"created:(\S+)\.\.", q).group(1) for q in windows}
    assert len(starts) == len(windows)  # different random windows
    assert len(draw.candidates) >= 10
    # A dormant repo cannot be created after its last allowed push.
    for q in windows:
        end = re.search(r"created:\S+\.\.(\S+)", q).group(1)
        assert end <= "2023-12-05"


def test_excluded_ids_are_never_returned():
    search = FakeSearch(total=50)
    cell = build_cells(["Go"], [(10, 50)], STRATA)[0]
    first = asyncio.run(search(cell.query(TODAY), 1))
    exclude = {it["id"] for it in first["items"][:40]}
    search.queries.clear()
    draw = asyncio.run(sample_cell(search, cell, 20, random.Random(0), TODAY, exclude=exclude))
    assert not exclude & {c["id"] for c in draw.candidates}
    assert len(draw.candidates) == 10


def test_empty_cell():
    draw = asyncio.run(sample_cell(FakeSearch(total=0), build_cells(["Go"], [(10, 50)], STRATA)[0],
                                   5, random.Random(0), TODAY))
    assert draw.candidates == [] and draw.searches == 1


def test_rest_search_sends_no_sort_by_default():
    seen = {}

    def handler(request):
        seen.update(dict(request.url.params))
        return httpx.Response(200, json={"total_count": 0, "items": []})

    async def go():
        c = GitHubClient(transport=httpx.MockTransport(handler), tokens=["t"])
        try:
            await c.search_repos("language:Go")
        finally:
            await c.close()

    asyncio.run(go())
    assert "sort" not in seen and seen["q"] == "language:Go"
