"""Grow the benchmark draw from 60 to 200 repos, label-blind, and build the labelling form.

The first 60 rows (``data/benchmark_draw.json``, seed 20260927) are copied untouched,
in the same order, so labels already made still line up. 140 more are added:

  jar   : 20 from the corpus database, 5 languages x 4 star buckets x 1.
  stale : 120 found live on GitHub, 4 last-push bands x 4 star buckets,
          12 languages spread evenly over every band. Weighted toward 1 to 4 years,
          where the hard decisions are.

Label-blind: nothing here reads ``repos.status``, any heuristic or any model.
Every new row records its slot, stratum, cell and seed. The plan of slots is fixed
by the seed, so a re-run only fills slots that are still empty (for example after
GitHub quota ran out or the token was rejected). Filled rows are never redrawn
and never re-fetched: the evidence the owner labelled stays the evidence the
model is scored on.

Output: ``data/benchmark_draw_200.json`` and ``tests/fixtures/eval_labeling_form.html``.
Run it through the CLI: ``necromancer benchmark draw``.
"""
from __future__ import annotations

import html
import json
import math
import random
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from necromancer.utils.readme_stats import (
    LINK_DUMP_PCT,
    MIN_LINK_LINES,
    link_line_count,
    link_line_pct,
)

BASE_PATH = Path("data/benchmark_draw.json")         # the original 60; read only
DRAW_PATH = Path("data/benchmark_draw_200.json")     # the grown draw
FORM_PATH = Path("tests/fixtures/eval_labeling_form.html")

#: The old form saved labels here as {full_name: {label, note}}. The new form
#: reads and writes the same key in the same shape, so nothing is lost.
STORAGE_KEY = "necro_eval_labels_v1"

BASE_SEED = 20260927
SEED = 20261205          # seed for the 140 new rows

# The first draw's layout, needed to name the cells of its rows.
V1_LANGUAGES = ["Python", "JavaScript", "TypeScript", "Go", "Rust"]
V1_STAR_BUCKETS = [(10, 50), (50, 200), (200, 1000), (1000, 5000)]
V1_PER_CELL = 2

# Non-overlapping buckets for the new rows.
STAR_BUCKETS = [(10, 49), (50, 199), (200, 999), (1000, 5000)]

JAR_LANGUAGES = V1_LANGUAGES   # the corpus only holds these five today
JAR_PER_CELL = 1

STALE_LANGUAGES = [
    "Python", "JavaScript", "TypeScript", "Go", "Rust", "Java",
    "C++", "C", "C#", "Ruby", "PHP", "Shell",
]
# (name, newest age in days, oldest age in days, slots per star bucket)
AGE_BANDS = [
    ("6m-1y", 182, 365, 6),
    ("1y-2y", 365, 730, 9),
    ("2y-4y", 730, 1460, 9),
    ("4y-8y", 1460, 2920, 6),
]
WINDOW_DAYS = 30        # each search looks at a random 30-day push window inside the band
SEARCH_ATTEMPTS = 4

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
LABELS = [name for name, _, _ in RUBRIC]

#: Evidence columns of ``repos`` (db/models.py) that the snapshot carries when known.
EVIDENCE_FIELDS = [
    "forks", "open_issues", "closed_issues", "open_prs", "merged_prs",
    "releases_count", "last_release_at", "commits_last_year", "total_commits",
    "recent_issues", "readme_path", "is_fork", "homepage", "archived", "default_branch",
]


class GitHubStop(Exception):
    """GitHub said no (bad token, rate limit, abuse limit). Stop and keep what we have."""


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def _now() -> datetime:
    return datetime.now(UTC)


def age_band(days: int | None) -> str:
    if days is None:
        return "unknown"
    if days < AGE_BANDS[0][1]:
        return "under 6m"
    for name, newest, oldest, _ in AGE_BANDS:
        if newest <= days < oldest:
            return name
    return "8y+"


def star_bucket(stars: int | None) -> str:
    stars = stars or 0
    for lo, hi in STAR_BUCKETS:
        if lo <= stars <= hi:
            return f"{lo}-{hi}"
    return "under 10" if stars < STAR_BUCKETS[0][0] else "over 5000"


def group_of(row: dict) -> str:
    """The reporting group: 'jar', or 'stale <age band>'."""
    if row.get("stratum") == "jar":
        return "jar"
    return f"stale {row.get('age_band') or age_band(row.get('pushed_days_ago'))}"


def _age_days(value, ref: datetime | None = None) -> int | None:
    if not value:
        return None
    try:
        pushed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if pushed.tzinfo is None:
        pushed = pushed.replace(tzinfo=UTC)
    return ((ref or _now()) - pushed).days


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


def summarize_raw_manifests(raw: dict[str, str]) -> str:
    """Parse raw manifest text first, then summarise. (The first draw skipped the
    parse step, so its stale rows all say 'no deps parsed'.)"""
    from necromancer.utils.deps import parse_dependencies

    parsed = {}
    for fname, text in raw.items():
        parsed[fname] = (parse_dependencies(fname, text) if text else None) or {}
    return summarize_deps(json.dumps(parsed)) if parsed else "none"


def _tier1_passes(description: str | None) -> bool:
    desc = (description or "").lower()
    return not any(marker in desc for marker in DEPRECATION_MARKERS)


# --------------------------------------------------------------------------
# The plan: every slot of the 140, fixed by the seed
# --------------------------------------------------------------------------

def slot_plan(seed: int = SEED) -> list[dict]:
    """All 140 new slots, in the order the form shows them (a seeded shuffle,
    so no run of one stratum sits together). ``n`` is the stable row number."""
    slots: list[dict] = []
    for lang in JAR_LANGUAGES:
        for lo, hi in STAR_BUCKETS:
            for k in range(JAR_PER_CELL):
                slots.append({
                    "stratum": "jar", "language": lang, "star_bucket": f"{lo}-{hi}",
                    "stars_lo": lo, "stars_hi": hi, "age_band": None,
                    "cell": f"jar|{lang}|{lo}-{hi}",
                })
    for band, newest, oldest, per_bucket in AGE_BANDS:
        n_band = per_bucket * len(STAR_BUCKETS)
        langs = (STALE_LANGUAGES * math.ceil(n_band / len(STALE_LANGUAGES)))[:n_band]
        random.Random(f"{seed}|langs|{band}").shuffle(langs)
        i = 0
        for lo, hi in STAR_BUCKETS:
            for _ in range(per_bucket):
                lang = langs[i]
                i += 1
                slots.append({
                    "stratum": "stale", "language": lang, "star_bucket": f"{lo}-{hi}",
                    "stars_lo": lo, "stars_hi": hi, "age_band": band,
                    "age_newest_days": newest, "age_oldest_days": oldest,
                    "cell": f"stale|{band}|{lo}-{hi}|{lang}",
                })
    # Name slots before shuffling so the names do not depend on display order.
    counters: dict[str, int] = {}
    for s in slots:
        counters[s["stratum"]] = counters.get(s["stratum"], 0) + 1
        s["slot"] = f"v2-{s['stratum']}-{counters[s['stratum']]:03d}"
        s["seed"] = seed
    random.Random(f"{seed}|order").shuffle(slots)
    for k, s in enumerate(slots):
        s["n"] = 61 + k
    return slots


def annotate_v1(rows: list[dict], seed: int = BASE_SEED) -> list[dict]:
    """Add bookkeeping keys to the first 60 rows. Existing keys are not changed."""
    out = []
    jar_i = stale_i = 0
    for k, row in enumerate(rows):
        r = dict(row)
        r["n"] = k + 1
        r["draw_round"] = 1
        if r.get("stratum") == "jar":
            lang = V1_LANGUAGES[jar_i // (len(V1_STAR_BUCKETS) * V1_PER_CELL)]
            lo, hi = V1_STAR_BUCKETS[(jar_i % (len(V1_STAR_BUCKETS) * V1_PER_CELL)) // V1_PER_CELL]
            r["seed"] = seed
            r["slot"] = f"v1-jar-{jar_i + 1:03d}"
            r["cell"] = f"jar|{lang}|{lo}-{hi}"
            r["star_bucket"] = f"{lo}-{hi}"
            r["age_band"] = None
            jar_i += 1
        else:
            r["seed"] = seed + 1   # the first draw seeded its stale pick with seed + 1
            r["slot"] = f"v1-stale-{stale_i + 1:03d}"
            r["cell"] = f"stale|pushed over 365d|{r.get('language')}"
            r["star_bucket"] = star_bucket(r.get("stars"))
            r["age_band"] = age_band(r.get("pushed_days_ago"))
            stale_i += 1
        r["group"] = group_of(r)
        r.setdefault("drawn_at", "2026-09-27")
        r.setdefault("evidence_source", "first draw (database / GraphQL, no activity counts)")
        out.append(r)
    return out


# --------------------------------------------------------------------------
# Jar: label-blind pick from the corpus database
# --------------------------------------------------------------------------

def _db_path() -> Path:
    from sqlalchemy.engine import make_url

    from necromancer.config import settings

    return Path(make_url(settings.database_url).database or "")


def _row_from_db(rec: sqlite3.Row, slot: dict, ref: datetime) -> dict:
    keys = rec.keys()
    row = {
        "full_name": rec["full_name"],
        "url": f"https://github.com/{rec['full_name']}",
        "stratum": "jar",
        "github_id": rec["github_id"],
        "stars": rec["stars"],
        "language": rec["language"],
        "description": rec["description"],
        "created_at": rec["created_at"],
        "pushed_at": rec["pushed_at"],
        "pushed_days_ago": _age_days(rec["pushed_at"], ref),
        "license": rec["license"] or "none",
        "size_kb": rec["size_kb"],
        "topics": json.loads(rec["topics"]) if rec["topics"] else [],
        "readme": rec["readme"],
        "file_tree": rec["file_tree"],
        "deps": summarize_deps(rec["deps"]),
        "source_note": "",
        "evidence_source": "corpus database copy",
    }
    for name in EVIDENCE_FIELDS:
        if name in keys and rec[name] is not None:
            value = rec[name]
            if name == "recent_issues" and isinstance(value, str):
                try:
                    value = json.loads(value)
                except json.JSONDecodeError:
                    pass
            if name in ("archived", "is_fork"):
                value = bool(value)
            row[name] = value
    return row


def pick_jar(con: sqlite3.Connection, slot: dict, exclude: set[str], ref: datetime) -> dict | None:
    """Seeded pick for one jar slot. Reads only language and stars to choose."""
    ids = [
        r[0] for r in con.execute(
            "SELECT github_id FROM repos WHERE language = ? AND stars BETWEEN ? AND ? "
            "ORDER BY github_id",
            (slot["language"], slot["stars_lo"], slot["stars_hi"]),
        )
    ]
    rng = random.Random(f"{slot['seed']}|{slot['slot']}")
    rng.shuffle(ids)
    for gid in ids:
        rec = con.execute("SELECT * FROM repos WHERE github_id = ?", (gid,)).fetchone()
        if rec is None or rec["full_name"] in exclude:
            continue
        return _row_from_db(rec, slot, ref)
    return None


# --------------------------------------------------------------------------
# Stale: live GitHub search + one GraphQL call for the evidence
# --------------------------------------------------------------------------

def row_from_graphql(parsed: dict, ref: datetime) -> dict:
    """Snapshot fields from one repo parsed by ``graphql_client.parse_repo_node``."""
    raw = {}
    if parsed.get("deps"):
        try:
            raw = json.loads(parsed["deps"])
        except (json.JSONDecodeError, TypeError):
            raw = {}
    full_name = parsed["full_name"]
    row = {
        "full_name": full_name,
        "url": f"https://github.com/{full_name}",
        "github_id": parsed.get("github_id"),
        "stars": parsed.get("stars") or 0,
        "language": parsed.get("language"),
        "description": parsed.get("description"),
        "created_at": parsed.get("created_at"),
        "pushed_at": parsed.get("pushed_at"),
        "pushed_days_ago": _age_days(parsed.get("pushed_at"), ref),
        "license": parsed.get("license") or "none",
        "size_kb": parsed.get("size_kb"),
        "topics": parsed.get("topics") or [],
        "readme": parsed.get("readme"),
        "file_tree": parsed.get("file_tree"),
        "deps": summarize_raw_manifests(raw) if raw else "none",
        "source_note": "",
        "is_empty": parsed.get("is_empty"),
        "evidence_source": "GitHub GraphQL at draw time (graphql_client.fetch_many)",
        "evidence_fetched_at": _now().isoformat(timespec="seconds"),
    }
    for name in EVIDENCE_FIELDS:
        if name in parsed:
            row[name] = parsed[name]
    row["archived"] = bool(parsed.get("archived"))
    return row


@dataclass
class GitHubAccess:
    """The project's REST and GraphQL clients, set to give up at the first
    401/403/429 instead of waiting, so a draw stops cleanly and can resume."""

    rest: object
    gql: object
    searches: int = 0
    graphql_calls: int = 0
    graphql_points: int = 0

    @classmethod
    def from_settings(cls, transport=None, tokens: list[str] | None = None) -> "GitHubAccess":
        from necromancer.github.client import GitHubClient
        from necromancer.github.graphql_client import GraphQLClient

        try:
            return cls(
                rest=GitHubClient(max_wait=0, max_retries=0, transport=transport, tokens=tokens),
                gql=GraphQLClient(max_wait=0, max_retries=0, transport=transport, tokens=tokens),
            )
        except ValueError as exc:
            raise GitHubStop(f"No GitHub token configured ({exc}). Put GITHUB_TOKENS in .env.") from exc

    @staticmethod
    def _stop(exc: Exception) -> GitHubStop:
        from necromancer.github.client import TokenRejectedError

        if isinstance(exc, TokenRejectedError):
            return GitHubStop("GitHub rejected the token (401 Bad credentials). Put a fresh token in "
                              "GITHUB_TOKENS in .env, then run `necromancer benchmark draw` again.")
        return GitHubStop(f"GitHub rate limit ({exc}). Wait for the reset, then run "
                          "`necromancer benchmark draw` again.")

    async def _guard(self, coro):
        from necromancer.github.client import RateLimitError, TokenRejectedError

        try:
            return await coro
        except (RateLimitError, TokenRejectedError) as exc:
            raise self._stop(exc) from exc

    async def check_token(self) -> dict:
        """GET /rate_limit costs nothing and tells us whether the token works."""
        resp = await self._guard(self.rest.request("GET", "/rate_limit"))
        res = resp.json().get("resources", {})
        return {k: (res.get(k) or {}).get("remaining") for k in ("core", "search", "graphql")}

    async def search(self, query: str, page: int = 1) -> dict:
        self.searches += 1
        # No sort: ordering by recency is what starved the old corpus of quiet repos.
        return await self._guard(self.rest.search_repos(query, per_page=100, page=page, sort=None))

    async def evidence(self, full_name: str, language: str | None, ref: datetime) -> dict | None:
        owner, _, name = full_name.partition("/")
        before = getattr(self.gql, "total_cost", 0)
        parsed = (await self._guard(self.gql.fetch_many([(owner, name, language)])))[0]
        self.graphql_calls += 1
        spent = getattr(self.gql, "total_cost", 0) - before
        self.graphql_points += spent if spent > 0 else 1
        if not parsed or not parsed.get("full_name"):
            return None
        return row_from_graphql(parsed, ref)

    async def close(self) -> None:
        for c in (self.rest, self.gql):
            try:
                await c.close()
            except Exception:
                pass


async def pick_stale(gh: GitHubAccess, slot: dict, exclude: set[str], ref: datetime) -> dict | None:
    """Seeded pick for one stale slot: a random 30-day push window inside the band,
    a random results page, a random repo on it. Only objective filters are used
    (not a fork, not archived, no deprecation words in the description: the same
    rules the production pipeline applies before the Archivist)."""
    rng = random.Random(f"{slot['seed']}|{slot['slot']}")
    newest, oldest = slot["age_newest_days"], slot["age_oldest_days"]
    lang = slot["language"]
    for attempt in range(SEARCH_ATTEMPTS):
        start = rng.randint(newest, max(newest, oldest - WINDOW_DAYS))
        hi_date = (ref - timedelta(days=start)).date()
        lo_date = hi_date - timedelta(days=WINDOW_DAYS)
        query = (f'language:"{lang}" stars:{slot["stars_lo"]}..{slot["stars_hi"]} '
                 f"pushed:{lo_date.isoformat()}..{hi_date.isoformat()} fork:false archived:false")
        result = await gh.search(query, page=1)
        pages = min(10, math.ceil((result.get("total_count") or 0) / 100))
        if pages == 0:
            continue
        page = rng.randint(1, pages)
        if page != 1:
            result = await gh.search(query, page=page)
        items = sorted(
            (it for it in result.get("items", [])
             if it.get("full_name") and it["full_name"] not in exclude
             and not it.get("fork") and not it.get("archived")
             and _tier1_passes(it.get("description"))),
            key=lambda it: it["id"],
        )
        if not items:
            continue
        item = rng.choice(items)
        row = await gh.evidence(item["full_name"], lang, ref)
        if row is None or row["full_name"] in exclude:
            continue
        row["stratum"] = "stale"
        row["search_query"] = query
        row["search_page"] = page
        if not row.get("language"):
            row["language"] = item.get("language") or lang
        return row
    return None


# --------------------------------------------------------------------------
# The draw file
# --------------------------------------------------------------------------

def _finish_row(row: dict, slot: dict, ref: datetime) -> dict:
    row = dict(row)
    row.update({
        "n": slot["n"], "draw_round": 2, "seed": slot["seed"], "slot": slot["slot"],
        "cell": slot["cell"], "stratum": slot["stratum"], "star_bucket": slot["star_bucket"],
        "age_band": slot["age_band"] if slot["stratum"] == "stale" else None,
        "drawn_at": ref.date().isoformat(),
    })
    row["group"] = group_of(row)
    return row


def load_base(path: Path = BASE_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def new_draw(base: dict, seed: int = SEED, ref: datetime | None = None) -> dict:
    ref = ref or _now()
    return {
        "what": ("Necromancer benchmark draw: 60 rows of the first draw (unchanged, same order) "
                 "plus 140 new slots. Label-blind: repos.status, heuristics and models were not read. "
                 "Ground truth is the owner's labels, kept in tests/fixtures/benchmark_labels.json."),
        "version": 2,
        "base_file": str(BASE_PATH).replace("\\", "/"),
        "base_seed": base.get("seed", BASE_SEED),
        "seed": seed,
        "reference_date": ref.date().isoformat(),
        "created_at": ref.isoformat(),
        "updated_at": ref.isoformat(),
        "planned": len(base["rows"]) + len(slot_plan(seed)),
        "rules": {
            "jar": "corpus database, language x star bucket x 1, seeded shuffle over github_id",
            "stale": ("GitHub search per slot: random 30-day pushed window inside the age band, "
                      "random results page (default order, no recency sort), random repo; fork:false archived:false, "
                      "no deprecation words in the description; evidence from one GraphQL query"),
            "age_bands_days": {name: [lo, hi] for name, lo, hi, _ in AGE_BANDS},
            "star_buckets": [f"{lo}-{hi}" for lo, hi in STAR_BUCKETS],
            "stale_languages": STALE_LANGUAGES,
        },
        "github": {"searches": 0, "graphql_calls": 0, "graphql_points": 0, "last_stop": None},
        "slots": [dict(s, filled=False, full_name=None) for s in slot_plan(seed)],
        "rows": annotate_v1(base["rows"], base.get("seed", BASE_SEED)),
    }


def load_or_create(base_path: Path = BASE_PATH, draw_path: Path = DRAW_PATH,
                   seed: int = SEED) -> dict:
    base = load_base(base_path)
    if draw_path.exists():
        draw = json.loads(draw_path.read_text(encoding="utf-8"))
        first = [r["full_name"] for r in draw["rows"] if r.get("draw_round") == 1]
        if first != [r["full_name"] for r in base["rows"]]:
            raise ValueError(f"{draw_path} does not start with the 60 rows of {base_path}; refusing to touch it.")
        if draw.get("seed") != seed:
            raise ValueError(f"{draw_path} was drawn with seed {draw.get('seed')}, not {seed}.")
        return draw
    return new_draw(base, seed)


def save_draw(draw: dict, path: Path = DRAW_PATH) -> None:
    draw["updated_at"] = _now().isoformat()
    draw["rows"].sort(key=lambda r: r["n"])
    draw["count"] = len(draw["rows"])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(draw, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def empty_slots(draw: dict, stratum: str | None = None) -> list[dict]:
    return [s for s in draw["slots"] if not s["filled"] and (stratum is None or s["stratum"] == stratum)]


def fill_jar(draw: dict, db_path: Path | None = None, ref: datetime | None = None) -> int:
    """Fill empty jar slots from a read-only connection to the corpus database."""
    slots = empty_slots(draw, "jar")
    if not slots:
        return 0
    db_path = db_path or _db_path()
    ref = ref or datetime.fromisoformat(draw["created_at"])
    con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    exclude = {r["full_name"] for r in draw["rows"]}
    filled = 0
    try:
        for slot in sorted(slots, key=lambda s: s["slot"]):
            row = pick_jar(con, slot, exclude, ref)
            if row is None:
                continue
            draw["rows"].append(_finish_row(row, slot, ref))
            exclude.add(row["full_name"])
            slot.update(filled=True, full_name=row["full_name"])
            filled += 1
    finally:
        con.close()
    return filled


async def fill_stale(draw: dict, gh: GitHubAccess, save=None, ref: datetime | None = None,
                     limit: int | None = None) -> tuple[int, str | None]:
    """Fill empty stale slots. Returns (filled, reason it stopped or None)."""
    slots = sorted(empty_slots(draw, "stale"), key=lambda s: s["slot"])
    if limit is not None:
        slots = slots[:limit]
    # Ages are measured from the date of the first v2 run, so a resumed run
    # searches the same bands.
    ref = ref or datetime.fromisoformat(draw["created_at"])
    exclude = {r["full_name"] for r in draw["rows"]}
    filled, stop = 0, None
    try:
        for slot in slots:
            try:
                row = await pick_stale(gh, slot, exclude, ref)
            except GitHubStop as exc:
                stop = str(exc)
                break
            if row is None:
                slot["misses"] = slot.get("misses", 0) + 1
                continue
            draw["rows"].append(_finish_row(row, slot, ref))
            exclude.add(row["full_name"])
            slot.update(filled=True, full_name=row["full_name"])
            filled += 1
            if save:
                save(draw)
    finally:
        g = draw["github"]
        g["searches"] += gh.searches
        g["graphql_calls"] += gh.graphql_calls
        g["graphql_points"] += gh.graphql_points
        g["last_stop"] = stop
        gh.searches = gh.graphql_calls = gh.graphql_points = 0
    return filled, stop


def draw_summary(draw: dict) -> dict:
    per = {"jar": {"planned": 0, "filled": 0}}
    per.update({f"stale {name}": {"planned": 0, "filled": 0} for name, _, _, _ in AGE_BANDS})
    for s in draw["slots"]:
        key = s["stratum"] if s["stratum"] == "jar" else f"stale {s['age_band']}"
        d = per.setdefault(key, {"planned": 0, "filled": 0})
        d["planned"] += 1
        d["filled"] += int(s["filled"])
    return {
        "rows": len(draw["rows"]),
        "planned": draw["planned"],
        "empty_slots": len(empty_slots(draw)),
        "new_by_stratum": per,
        "github": draw.get("github", {}),
    }


# --------------------------------------------------------------------------
# The labelling form
# --------------------------------------------------------------------------

README_HEAD = 2000          # exactly what the Archivist prompt shows
README_TAIL_CAP = 60_000    # keep the file a sane size


def _form_row(row: dict) -> dict:
    readme = row.get("readme") or ""
    tail = readme[README_HEAD:]
    evidence = {k: row[k] for k in EVIDENCE_FIELDS if row.get(k) not in (None, "", [])}
    evidence.pop("readme_path", None)
    evidence.pop("default_branch", None)
    return {
        "n": row["n"],
        "full_name": row["full_name"],
        "url": row.get("url") or f"https://github.com/{row['full_name']}",
        "stars": row.get("stars"),
        "language": row.get("language") or "?",
        "description": row.get("description") or "",
        "created": str(row.get("created_at") or "?")[:10],
        "pushed": str(row.get("pushed_at") or "?")[:10],
        "age_days": row.get("pushed_days_ago"),
        "drawn_at": row.get("drawn_at") or "",
        "license": row.get("license") or "none",
        "size_kb": row.get("size_kb"),
        "topics": row.get("topics") or [],
        "deps": row.get("deps") or "none",
        "file_tree": row.get("file_tree") or "",
        "link_pct": link_line_pct(row.get("readme")),
        "link_count": link_line_count(row.get("readme")),
        "readme_len": len(readme),
        "readme_path": row.get("readme_path") or "",
        "head": readme[:README_HEAD],
        "tail": tail[:README_TAIL_CAP],
        "tail_cut": max(0, len(tail) - README_TAIL_CAP),
        "evidence": evidence,
    }


def build_form(draw: dict) -> str:
    rows = sorted(draw["rows"], key=lambda r: r["n"])
    data = {
        "storage_key": STORAGE_KEY,
        "base_seed": draw.get("base_seed", BASE_SEED),
        "seed": draw.get("seed"),
        "planned": draw.get("planned", len(rows)),
        "labels": LABELS,
        "rows": [_form_row(r) for r in rows],
    }
    # "<" written as < keeps "</script>" or "<!--" in a README from ending the block.
    payload = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    # The form shows no em or en dashes; a hyphen keeps the evidence readable.
    payload = payload.translate({0x2012: "-", 0x2013: "-", 0x2014: "-", 0x2015: "-"})
    rubric_html = "".join(
        f"<tr><td class='lab'>{i}. {html.escape(name)}</td><td class='bin'>{html.escape(binary)}</td>"
        f"<td>{html.escape(desc)}</td></tr>"
        for i, (name, binary, desc) in enumerate(RUBRIC, 1)
    )
    return (FORM_TEMPLATE
            .replace("__COUNT__", str(len(rows)))
            .replace("__RUBRIC__", rubric_html)
            .replace("__DATA__", payload))


def write_form(draw: dict, path: Path = FORM_PATH) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(build_form(draw), encoding="utf-8")
    return path


FORM_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Necromancer benchmark labelling (__COUNT__ repos)</title>
<style>
  :root { --bg:#0d1117; --card:#161b22; --line:#30363d; --fg:#e6edf3; --mut:#8b949e;
          --ok:#238636; --warn:#d29922; --acc:#58a6ff; --skip:#6e7681; }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--bg); color:var(--fg);
         font:15px/1.5 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; }
  .top { position:sticky; top:0; z-index:5; background:#0d1117f5; border-bottom:1px solid var(--line);
         padding:8px 16px; }
  .bar { display:flex; gap:10px; align-items:center; justify-content:space-between; flex-wrap:wrap; }
  h1 { margin:0; font-size:14px; font-weight:700; }
  .btns { display:flex; gap:8px; align-items:center; flex-wrap:wrap; }
  button, .filebtn { background:var(--ok); color:#fff; border:0; border-radius:6px; padding:5px 12px;
           font:inherit; font-size:13px; font-weight:700; cursor:pointer; }
  button.ghost, .filebtn { background:transparent; border:1px solid var(--line); color:var(--mut); font-weight:400; }
  #count { color:var(--mut); font-size:13px; }
  #count b { color:var(--acc); }
  #remind { margin-top:6px; font-size:12.5px; padding:4px 10px; border-radius:6px;
            border:1px solid var(--warn); color:var(--warn); }
  #remind.fresh { border-color:var(--line); color:var(--mut); }
  .panel { display:none; padding:6px 0; }
  .panel.open { display:block; }
  .rubric { width:100%; border-collapse:collapse; margin:6px 0; font-size:13px; }
  .rubric td,.rubric th { border:1px solid var(--line); padding:5px 8px; text-align:left; vertical-align:top; }
  .rubric .lab { color:var(--acc); font-weight:700; white-space:nowrap; }
  .rubric .bin { white-space:nowrap; }
  .keys { font-size:12.5px; color:var(--mut); columns:2; }
  kbd { border:1px solid var(--line); border-radius:4px; padding:0 5px; color:var(--fg); font-size:12px; }
  .wrap { display:flex; gap:16px; max-width:1240px; margin:0 auto; padding:14px 16px; }
  nav { width:250px; flex:none; position:sticky; top:96px; align-self:flex-start; }
  #grid { display:grid; grid-template-columns:repeat(10, 1fr); gap:3px; }
  #grid a { display:block; text-align:center; font-size:10px; padding:2px 0; border-radius:3px;
            border:1px solid var(--line); color:var(--mut); text-decoration:none; cursor:pointer; }
  #grid a.done { background:#23863655; color:var(--fg); border-color:#238636; }
  #grid a.skip { background:#6e768133; border-style:dashed; }
  #grid a.cur { outline:2px solid var(--acc); color:var(--fg); }
  #grid a.gap { opacity:.3; border-style:dotted; cursor:default; }
  .rhead a { color:var(--acc); }
  nav .hint { font-size:11.5px; color:var(--mut); margin-top:8px; }
  main { flex:1; min-width:0; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:16px; }
  .card.done { border-color:var(--ok); }
  .card header { display:flex; gap:10px; align-items:baseline; margin-bottom:8px; flex-wrap:wrap; }
  .idx { color:var(--mut); }
  .name { color:var(--acc); text-decoration:none; font-weight:700; font-size:17px; word-break:break-all; }
  .name:hover { text-decoration:underline; }
  .live { font-size:11px; color:var(--mut); }
  .state { margin-left:auto; font-size:12px; color:var(--mut); }
  .meta { display:flex; gap:14px; flex-wrap:wrap; color:var(--mut); font-size:12.5px; margin-bottom:8px; }
  .desc { margin:6px 0 8px; }
  .kv { margin:3px 0; font-size:13px; color:#c9d1d9; word-break:break-word; }
  .kv b { color:var(--mut); font-weight:400; }
  .issues { margin:2px 0 0 18px; padding:0; font-size:12.5px; color:#c9d1d9; }
  .rbox { margin-top:10px; }
  .rhead { display:flex; justify-content:space-between; color:var(--mut); font-size:12.5px; }
  pre { white-space:pre-wrap; word-break:break-word; background:#0d1117; border:1px solid var(--line);
        border-radius:6px; padding:10px; font-size:12.5px; color:#c9d1d9; margin:4px 0; }
  pre.head { max-height:16em; overflow:auto; }
  pre.head.expanded { max-height:none; }
  details summary { cursor:pointer; color:var(--mut); font-size:12.5px; }
  .labels { display:flex; gap:8px; flex-wrap:wrap; margin-top:12px; }
  .opt { border:1px solid var(--line); border-radius:6px; padding:6px 10px; cursor:pointer;
         font-size:13px; user-select:none; }
  .opt input { margin:0 4px 0 0; }
  .opt:has(input:checked) { border-color:var(--acc); background:#1f6feb33; }
  .opt kbd { margin-right:4px; }
  .notes { width:100%; margin-top:10px; background:#0d1117; border:1px solid var(--line);
           border-radius:6px; padding:8px 10px; color:var(--fg); font:inherit; font-size:13px; }
  .navrow { display:flex; gap:8px; margin-top:12px; align-items:center; flex-wrap:wrap; font-size:12.5px; color:var(--mut); }
  .flash { color:var(--ok); }
  label.auto { font-size:12.5px; color:var(--mut); }
  @media (max-width: 860px) { nav { display:none; } }
</style>
</head>
<body>
<div class="top" id="top">
  <div class="bar">
    <h1>Necromancer benchmark: hand-label <span id="total">__COUNT__</span> repos</h1>
    <div class="btns">
      <span id="count"></span>
      <button class="ghost" id="rubric-btn" title="R">Rubric</button>
      <button class="ghost" id="keys-btn" title="?">Keys</button>
      <button id="export">Export labels (JSON)</button>
      <label class="filebtn" title="Merge labels from an export file">Import JSON<input type="file" id="import" accept=".json,application/json" hidden></label>
      <button class="ghost" id="clear">Clear all</button>
    </div>
  </div>
  <div id="remind"></div>
  <div class="panel" id="rubric">
    <table class="rubric">
      <tr><th>label</th><th>binary</th><th>definition (the law for this benchmark)</th></tr>
      __RUBRIC__
    </table>
  </div>
  <div class="panel" id="keys">
    <div class="keys">
      <div><kbd>1</kbd>..<kbd>5</kbd> pick a label (order of the rubric)</div>
      <div><kbd>0</kbd> remove the label</div>
      <div><kbd>J</kbd> or <kbd>&rarr;</kbd> next repo</div>
      <div><kbd>K</kbd> or <kbd>&larr;</kbd> previous repo</div>
      <div><kbd>S</kbd> skip for now, go to the next unlabelled</div>
      <div><kbd>U</kbd> jump to the next unlabelled</div>
      <div><kbd>N</kbd> write a note (<kbd>Enter</kbd> or <kbd>Esc</kbd> to leave it)</div>
      <div><kbd>E</kbd> expand or fold the README</div>
      <div><kbd>A</kbd> auto-advance after a label on/off</div>
      <div><kbd>R</kbd> rubric, <kbd>?</kbd> this list</div>
    </div>
  </div>
</div>
<div class="wrap">
  <nav>
    <div id="grid"></div>
    <div class="hint">Green: labelled. Dashed: skipped. Labels save in this browser as you go. Export to keep them safe.</div>
  </nav>
  <main>
    <section class="card" id="card">
      <header>
        <span class="idx" id="c-idx"></span>
        <a class="name" id="c-name" target="_blank" rel="noopener noreferrer"></a>
        <span class="live">(the live page may differ from this snapshot)</span>
        <span class="state" id="c-state"></span>
      </header>
      <div class="meta" id="c-meta"></div>
      <p class="desc" id="c-desc"></p>
      <div id="c-kv"></div>
      <div class="rbox">
        <div class="rhead"><span id="c-rlabel"></span><a href="#" id="c-expand">expand (E)</a></div>
        <pre class="head" id="c-head"></pre>
        <details id="c-taild"><summary id="c-tails"></summary><pre id="c-tail"></pre></details>
      </div>
      <div class="labels" id="c-labels"></div>
      <input class="notes" id="c-note" type="text" placeholder="optional notes / why" autocomplete="off">
      <div class="navrow">
        <button class="ghost" id="prev">&larr; prev (K)</button>
        <button class="ghost" id="next">next (J) &rarr;</button>
        <button class="ghost" id="skip">skip (S)</button>
        <button class="ghost" id="nextun">next unlabelled (U)</button>
        <label class="auto"><input type="checkbox" id="auto"> auto-advance (A)</label>
        <span class="flash" id="flash"></span>
      </div>
    </section>
  </main>
</div>
<script type="application/json" id="data">__DATA__</script>
<script>
(function () {
'use strict';
const DATA = JSON.parse(document.getElementById('data').textContent);
const KEY = DATA.storage_key;               // same key and shape as the first form
const BACKUP_KEY = KEY + '_backup';
const EXPORT_KEY = 'necro_eval_export_meta';
const POS_KEY = 'necro_eval_pos';
const PREF_KEY = 'necro_eval_prefs';
const RKEY = 'necro_eval_rubric_open';      // the first form's rubric toggle
const LABELS = DATA.labels;
const ROWS = DATA.rows;
const BY_NAME = new Map(ROWS.map((r, i) => [r.full_name, i]));
let cur = 0;

// ---- storage: read whatever the old form left, keep every entry ----
let storeOk = true;   // false when the saved value cannot be read: then never write over it
function load() {
  const text = localStorage.getItem(KEY);
  let raw = null;
  try { raw = JSON.parse(text); } catch (e) { raw = undefined; }
  if (text != null && (raw === undefined || !raw || typeof raw !== 'object' || Array.isArray(raw))) {
    if (storeOk) { try { localStorage.setItem(KEY + '_unreadable', text); } catch (e) {} }
    storeOk = false;
    return {};
  }
  if (!raw) return {};
  for (const k of Object.keys(raw)) {
    const v = raw[k];
    if (typeof v === 'string') raw[k] = LABELS.includes(v) ? { label: v } : { note: v };
    else if (!v || typeof v !== 'object') delete raw[k];
  }
  return raw;   // entries for repos not in this draw are kept untouched
}
let state = load();
function save() {
  if (!storeOk) { alert('The labels saved in this browser could not be read, so nothing is written over them. ' +
                        'A copy is under "' + KEY + '_unreadable". Export, then ask for help.'); return; }
  localStorage.setItem(KEY, JSON.stringify(state)); refreshTop();
}
function rec(name) { return state[name] || (state[name] = {}); }
function backup(why) {
  try { localStorage.setItem(BACKUP_KEY, JSON.stringify({ at: new Date().toISOString(), why: why, state: load() })); } catch (e) {}
}
function prefs() { try { return JSON.parse(localStorage.getItem(PREF_KEY)) || {}; } catch (e) { return {}; } }
function setPref(k, v) { const p = prefs(); p[k] = v; localStorage.setItem(PREF_KEY, JSON.stringify(p)); }

function isLabelled(r) { const s = state[r.full_name]; return !!(s && LABELS.includes(s.label)); }
function isSkipped(r) { const s = state[r.full_name]; return !!(s && s.skip && !isLabelled(r)); }
function signature() {
  return ROWS.map(r => { const s = state[r.full_name] || {}; return (s.label || '') + '|' + (s.note || ''); }).join('\n');
}
function hash(str) { let h = 5381; for (let i = 0; i < str.length; i++) h = ((h * 33) ^ str.charCodeAt(i)) >>> 0; return h.toString(16); }

// ---- navigation grid ----
const grid = document.getElementById('grid');
const cells = [];
(function buildGrid() {
  let expect = 1;
  ROWS.forEach((r, i) => {
    while (expect < r.n) {           // rows not drawn yet keep their number free
      const gap = document.createElement('a'); gap.className = 'gap'; gap.textContent = expect; gap.title = 'not drawn yet'; grid.appendChild(gap); expect++;
    }
    const a = document.createElement('a');
    a.textContent = r.n; a.title = '#' + r.n;
    a.addEventListener('click', () => go(i));
    grid.appendChild(a); cells.push(a); expect = r.n + 1;
  });
})();

function refreshTop() {
  let done = 0, skipped = 0;
  ROWS.forEach((r, i) => {
    const d = isLabelled(r), s = isSkipped(r);
    if (d) done++; if (s) skipped++;
    cells[i].classList.toggle('done', d);
    cells[i].classList.toggle('skip', s);
    cells[i].classList.toggle('cur', i === cur);
  });
  const nu = nextUnlabelled(cur, false);
  document.getElementById('count').innerHTML =
    '<b>' + done + '</b> / ' + ROWS.length + ' labelled' + (skipped ? ' &middot; ' + skipped + ' skipped' : '') +
    (DATA.planned > ROWS.length ? ' &middot; ' + (DATA.planned - ROWS.length) + ' still to be drawn' : '') +
    (nu >= 0 ? ' &middot; next unlabelled #' + ROWS[nu].n : ' &middot; all labelled');
  const meta = (() => { try { return JSON.parse(localStorage.getItem(EXPORT_KEY)) || null; } catch (e) { return null; } })();
  const sig = hash(signature());
  const el = document.getElementById('remind');
  if (!done) { el.className = 'fresh'; el.textContent = 'Labels save in this browser as you go. Export them to a file now and then: browser storage can be wiped.'; }
  else if (!meta) { el.className = ''; el.textContent = 'Not exported yet: ' + done + ' labels live only in this browser. Press "Export labels (JSON)".'; }
  else if (meta.sig !== sig) { el.className = ''; el.textContent = 'Changes since your last export (' + new Date(meta.at).toLocaleString() + '). Export again to keep them safe.'; }
  else { el.className = 'fresh'; el.textContent = 'Everything is exported (last export ' + new Date(meta.at).toLocaleString() + ').'; }
}

function nextUnlabelled(from, includeSkipped) {
  const n = ROWS.length;
  for (const allowSkip of (includeSkipped ? [false, true] : [false])) {
    for (let k = 1; k <= n; k++) {
      const i = (from + k) % n, r = ROWS[i];
      if (!isLabelled(r) && (allowSkip || !isSkipped(r))) return i;
    }
  }
  return -1;
}

// ---- render one repo ----
function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
function kv(label, value) { const p = el('p', 'kv'); p.appendChild(el('b', null, label + ': ')); p.appendChild(document.createTextNode(value)); return p; }
const EV_NAMES = {
  archived: 'archived', is_fork: 'fork', homepage: 'homepage', forks: 'forks',
  open_issues: 'open issues', closed_issues: 'closed issues', open_prs: 'open PRs', merged_prs: 'merged PRs',
  releases_count: 'releases', last_release_at: 'last release', commits_last_year: 'commits in the year before the draw',
  total_commits: 'commits in total'
};

function render() {
  const r = ROWS[cur];
  const s = state[r.full_name] || {};
  document.getElementById('c-idx').textContent = '#' + String(r.n).padStart(2, '0') + ' (' + (cur + 1) + ' of ' + ROWS.length + ')';
  const name = document.getElementById('c-name'); name.textContent = r.full_name; name.href = r.url;
  const meta = document.getElementById('c-meta'); meta.textContent = '';
  const age = (r.age_days != null) ? ' (' + r.age_days + ' days before the draw' + (r.drawn_at ? ' on ' + r.drawn_at : '') + ')' : '';
  [r.stars + ' stars', r.language, 'created ' + r.created, 'pushed ' + r.pushed + age, r.license,
   (r.size_kb != null ? r.size_kb + ' KB' : 'size unknown'), 'link-ratio ' + r.link_pct + '% (' + r.link_count + ' links)']
    .forEach(t => meta.appendChild(el('span', null, t)));
  document.getElementById('c-desc').textContent = r.description || '(no description)';
  const box = document.getElementById('c-kv'); box.textContent = '';
  box.appendChild(kv('deps', r.deps));
  box.appendChild(kv('topics', r.topics.length ? r.topics.join(', ') : 'none'));
  box.appendChild(kv('files', r.file_tree || '(not fetched)'));
  const ev = r.evidence || {};
  const evParts = Object.keys(EV_NAMES).filter(k => k in ev).map(k => {
    let v = ev[k]; if (typeof v === 'boolean') v = v ? 'yes' : 'no'; if (k === 'last_release_at') v = String(v).slice(0, 10);
    return EV_NAMES[k] + ' ' + v;
  });
  if (evParts.length) box.appendChild(kv('activity', evParts.join(' · ')));
  if (Array.isArray(ev.recent_issues) && ev.recent_issues.length) {
    box.appendChild(kv('recent issues', ''));
    const ul = el('ul', 'issues');
    ev.recent_issues.forEach(it => ul.appendChild(el('li', null, '[' + (it.state || '?') + ' ' + (it.created || '') + '] ' + (it.title || ''))));
    box.appendChild(ul);
  }
  document.getElementById('c-rlabel').textContent = 'README' + (r.readme_path ? ' (' + r.readme_path + ')' : '') +
    ': first 2000 chars, exactly what the Archivist model sees (' + r.readme_len + ' total)';
  const head = document.getElementById('c-head');
  head.textContent = r.head ? r.head + (r.readme_len > 2000 ? '...' : '') : '(no README in snapshot)';
  head.classList.toggle('expanded', !!prefs().expanded);
  head.scrollTop = 0;
  const td = document.getElementById('c-taild'), tp = document.getElementById('c-tail');
  td.open = false; tp.textContent = '';
  td.style.display = r.tail ? '' : 'none';
  document.getElementById('c-tails').textContent = 'README remainder (chars 2001 on' + (r.tail_cut ? ', ' + r.tail_cut + ' chars cut' : '') + ')';
  const labels = document.getElementById('c-labels'); labels.textContent = '';
  LABELS.forEach((L, i) => {
    const lab = el('label', 'opt');
    const inp = el('input'); inp.type = 'radio'; inp.name = 'lbl'; inp.value = L; inp.checked = s.label === L;
    inp.addEventListener('change', () => setLabel(L));
    lab.appendChild(inp); lab.appendChild(el('kbd', null, String(i + 1))); lab.appendChild(el('span', null, L));
    labels.appendChild(lab);
  });
  document.getElementById('c-note').value = s.note || '';
  document.getElementById('card').classList.toggle('done', isLabelled(r));
  document.getElementById('c-state').textContent = isLabelled(r) ? 'labelled' : (isSkipped(r) ? 'skipped' : '');
  document.getElementById('flash').textContent = '';
  refreshTop();
}

document.getElementById('c-taild').addEventListener('toggle', function () {
  const tp = document.getElementById('c-tail');
  if (this.open && !tp.textContent) tp.textContent = ROWS[cur].tail;   // fill only when opened
});

function go(i) {
  if (!ROWS.length) return;
  cur = Math.max(0, Math.min(ROWS.length - 1, i));
  localStorage.setItem(POS_KEY, ROWS[cur].full_name);
  if (location.hash !== '#' + ROWS[cur].n) history.replaceState(null, '', '#' + ROWS[cur].n);
  render();
  window.scrollTo(0, 0);
}

let advanceTimer = null;
function setLabel(L) {
  const r = ROWS[cur]; const s = rec(r.full_name);
  if (L) { s.label = L; delete s.skip; } else { delete s.label; }
  s.t = new Date().toISOString();
  save(); render();
  if (L) {
    document.getElementById('flash').textContent = 'saved: ' + L;
    if (prefs().auto) {
      clearTimeout(advanceTimer);
      advanceTimer = setTimeout(() => { const n = nextUnlabelled(cur, false); if (n >= 0) go(n); }, 250);
    }
  }
}
function skip() {
  const r = ROWS[cur];
  if (!isLabelled(r)) { rec(r.full_name).skip = true; save(); }
  const n = nextUnlabelled(cur, false); if (n >= 0) go(n); else render();
}

document.getElementById('c-note').addEventListener('input', e => {
  const s = rec(ROWS[cur].full_name); s.note = e.target.value; save();
});
document.getElementById('prev').onclick = () => go(cur - 1);
document.getElementById('next').onclick = () => go(cur + 1);
document.getElementById('skip').onclick = skip;
document.getElementById('nextun').onclick = () => { const n = nextUnlabelled(cur, true); if (n >= 0) go(n); };
const autoBox = document.getElementById('auto');
autoBox.checked = !!prefs().auto;
autoBox.onchange = () => setPref('auto', autoBox.checked);
document.getElementById('c-expand').onclick = e => { e.preventDefault(); toggleExpand(); };
function toggleExpand() { setPref('expanded', !prefs().expanded); document.getElementById('c-head').classList.toggle('expanded', !!prefs().expanded); }
function toggle(id, on) {
  const p = document.getElementById(id); const open = on == null ? !p.classList.contains('open') : on;
  p.classList.toggle('open', open); if (id === 'rubric') localStorage.setItem(RKEY, open ? '1' : '0');
}
document.getElementById('rubric-btn').onclick = () => toggle('rubric');
document.getElementById('keys-btn').onclick = () => toggle('keys');
toggle('rubric', localStorage.getItem(RKEY) === '1');

document.addEventListener('keydown', e => {
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  const t = e.target;
  if (t && (t.tagName === 'INPUT' && t.type === 'text' || t.tagName === 'TEXTAREA')) {
    if (e.key === 'Escape' || e.key === 'Enter') { t.blur(); e.preventDefault(); }
    return;
  }
  const k = e.key;
  if (k >= '1' && k <= String(LABELS.length)) { setLabel(LABELS[Number(k) - 1]); e.preventDefault(); return; }
  switch (k) {
    case '0': setLabel(null); break;
    case 'j': case 'J': case 'ArrowRight': go(cur + 1); break;
    case 'k': case 'K': case 'ArrowLeft': go(cur - 1); break;
    case 's': case 'S': skip(); break;
    case 'u': case 'U': { const n = nextUnlabelled(cur, true); if (n >= 0) go(n); break; }
    case 'n': case 'N': document.getElementById('c-note').focus(); break;
    case 'e': case 'E': toggleExpand(); break;
    case 'a': case 'A': autoBox.checked = !autoBox.checked; setPref('auto', autoBox.checked); break;
    case 'r': case 'R': toggle('rubric'); break;
    case '?': toggle('keys'); break;
    default: return;
  }
  e.preventDefault();
});

// ---- export ----
document.getElementById('export').onclick = () => {
  state = load();
  const labels = ROWS.map(r => {
    const s = state[r.full_name] || {};
    return { n: r.n, full_name: r.full_name, expected: LABELS.includes(s.label) ? s.label : null,
             reason: s.note || '', skipped: !!(s.skip && !LABELS.includes(s.label)), language: r.language };
  });
  const out = { form: 'necromancer-benchmark-labels', form_version: 2, storage_key: KEY,
                exported_at: new Date().toISOString(), base_seed: DATA.base_seed, seed: DATA.seed,
                total: ROWS.length, labelled: labels.filter(x => x.expected).length, labels: labels };
  const blob = new Blob([JSON.stringify(out, null, 2)], { type: 'application/json' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'necromancer_benchmark_labels_' + new Date().toISOString().slice(0, 10) + '.json';
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  localStorage.setItem(EXPORT_KEY, JSON.stringify({ at: new Date().toISOString(), sig: hash(signature()) }));
  refreshTop();
};

// ---- import: merge, ask before replacing anything ----
function mergeImport(text) {
  let data;
  try { data = JSON.parse(text); } catch (e) { alert('That file is not JSON.'); return null; }
  const list = Array.isArray(data) ? data : (data && Array.isArray(data.labels) ? data.labels : null);
  if (!list) { alert('That file is not a label export from this form.'); return null; }
  state = load();
  const add = [], conflicts = [], unknown = [];
  for (const x of list) {
    if (!x || typeof x.full_name !== 'string') continue;
    const label = LABELS.includes(x.expected) ? x.expected : (LABELS.includes(x.label) ? x.label : null);
    const note = (typeof x.reason === 'string' ? x.reason : (typeof x.note === 'string' ? x.note : '')) || '';
    if (!label && !note && !x.skipped) continue;
    if (!BY_NAME.has(x.full_name)) unknown.push(x.full_name);
    const s = state[x.full_name] || {};
    const labelClash = label && s.label && s.label !== label;
    const noteClash = note && s.note && s.note !== note;
    if (labelClash || noteClash) conflicts.push({ name: x.full_name, label: label, note: note, mine: s });
    else add.push({ name: x.full_name, label: label, note: note, skipped: !!x.skipped });
  }
  let take = false;
  if (conflicts.length) {
    take = confirm(conflicts.length + ' repos have a different label or note in the file than in this browser:\n\n' +
      conflicts.slice(0, 15).map(c => '  ' + c.name + ': yours ' + (c.mine.label || '-') + ', file ' + (c.label || '-')).join('\n') +
      (conflicts.length > 15 ? '\n  ...' : '') +
      '\n\nOK = use the file for these. Cancel = keep yours (the rest is merged either way).');
  }
  backup('before import');
  let added = 0, replaced = 0;
  for (const a of add) {
    const s = rec(a.name); let changed = false;
    if (a.label && !s.label) { s.label = a.label; delete s.skip; changed = true; }
    if (a.note && !s.note) { s.note = a.note; changed = true; }
    if (a.skipped && !s.label && !s.skip) { s.skip = true; changed = true; }
    if (changed) added++;
  }
  if (take) for (const c of conflicts) {
    const s = rec(c.name);
    if (c.label) { s.label = c.label; delete s.skip; }
    if (c.note) s.note = c.note;
    replaced++;
  }
  save(); render();
  const msg = 'Merged: ' + added + ' added, ' + replaced + ' replaced, ' + (conflicts.length - replaced) + ' kept as they were' +
    (unknown.length ? ', ' + unknown.length + ' not in this draw (kept aside)' : '') + '.';
  alert(msg);
  return { added: added, replaced: replaced, conflicts: conflicts.length, unknown: unknown.length };
}
window.necroMergeImport = mergeImport;   // used by the automated check
document.getElementById('import').addEventListener('change', e => {
  const f = e.target.files && e.target.files[0]; if (!f) return;
  const reader = new FileReader();
  reader.onload = () => { mergeImport(String(reader.result)); e.target.value = ''; };
  reader.readAsText(f);
});

document.getElementById('clear').onclick = () => {
  const typed = prompt('This wipes every label in this browser. A copy is kept under "' + BACKUP_KEY + '".\nType CLEAR to go on.');
  if (typed !== 'CLEAR') return;
  backup('before clear all');
  state = {}; localStorage.removeItem(KEY); render();
};

window.addEventListener('hashchange', () => {
  const i = ROWS.findIndex(r => r.n === Number((location.hash || '').slice(1)));
  if (i >= 0 && i !== cur) go(i);
});
window.addEventListener('storage', e => { if (e.key === KEY) { state = load(); render(); } });

// ---- start where the labeller left off ----
if (!ROWS.length) { document.getElementById('card').textContent = 'No repos in this draw yet.'; return; }
if (storeOk && localStorage.getItem(KEY) != null) localStorage.setItem(KEY, JSON.stringify(state));   // normalised in place, nothing dropped
let start = 0;
const fromHash = Number((location.hash || '').slice(1));
const idxByN = ROWS.findIndex(r => r.n === fromHash);
if (idxByN >= 0) start = idxByN;
else {
  const pos = localStorage.getItem(POS_KEY);
  if (pos && BY_NAME.has(pos)) start = BY_NAME.get(pos);
  else { const n = nextUnlabelled(ROWS.length - 1, true); start = n >= 0 ? n : 0; }
}
go(start);
})();
</script>
</body>
</html>
"""
