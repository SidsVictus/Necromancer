"""SQLite FTS5 keyword index over repo text.

Kept in its own virtual table (``repo_fts``, rowid = ``repos.id``) that this
module creates and maintains, because it is not an ORM table. Each row stores
a cheap signature of its source fields, so a sync only rewrites rows that
changed.
"""
from __future__ import annotations

import hashlib

from typing import Callable

from loguru import logger
from sqlalchemy import func, select, text

from necromancer.db.models import Repo
from necromancer.embeddings.text import clean_inline, humanize_name, parse_topics, readme_text

TABLE = "repo_fts"

#: Column weights for bm25: a hit in the name counts far more than one deep in the README.
WEIGHTS = {"name": 10.0, "description": 4.0, "topics": 4.0, "summary": 3.0, "readme": 1.0}
COLUMNS = tuple(WEIGHTS)

#: README text kept in the index; past this it is mostly reference material.
README_CHARS = 20000

_CREATE = (
    f"CREATE VIRTUAL TABLE IF NOT EXISTS {TABLE} USING fts5("
    "name, description, topics, summary, readme, sig UNINDEXED, "
    "tokenize = 'porter unicode61 remove_diacritics 2')"
)


def ensure_table(session) -> None:
    session.execute(text(_CREATE))


def _sig(full_name, readme_len, summary, description, topics) -> str:
    """Cheap fingerprint of the indexed fields, computed without reading the README."""
    raw = f"{full_name}|{readme_len or 0}|{summary or ''}|{len(description or '')}|{topics or ''}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def index_fields(repo) -> dict[str, str]:
    full_name = repo.full_name or ""
    short = full_name.rsplit("/", 1)[-1]
    name_bits = {full_name.replace("/", " "), short, humanize_name(full_name)}
    topics = parse_topics(repo.topics)
    return {
        "name": " ".join(sorted(b for b in name_bits if b)),
        "description": clean_inline(repo.description),
        "topics": " ".join(topics + [t.replace("-", " ") for t in topics if "-" in t]),
        "summary": clean_inline(repo.summary),
        "readme": readme_text(repo.readme)[:README_CHARS],
    }


def sync_fts(session_factory: Callable | None = None, batch: int = 200) -> int:
    """Create the index if needed and refresh rows that changed. Returns the
    number of rows written or removed."""
    if session_factory is None:
        from necromancer.db.session import get_session as session_factory
    with session_factory() as session:
        ensure_table(session)
        have = dict(session.execute(text(f"SELECT rowid, sig FROM {TABLE}")).all())
        rows = session.execute(
            select(
                Repo.id, Repo.full_name, func.length(Repo.readme), Repo.summary, Repo.description, Repo.topics
            )
        ).all()
        want = {r[0]: _sig(r[1], r[2], r[3], r[4], r[5]) for r in rows}
        gone = [rid for rid in have if rid not in want]
        for rid in gone:
            session.execute(text(f"DELETE FROM {TABLE} WHERE rowid = :id"), {"id": rid})
    changed = [rid for rid, sig in want.items() if have.get(rid) != sig]
    for start in range(0, len(changed), batch):
        ids = changed[start : start + batch]
        with session_factory() as session:
            for repo in session.query(Repo).filter(Repo.id.in_(ids)).all():
                fields = index_fields(repo)
                session.execute(text(f"DELETE FROM {TABLE} WHERE rowid = :id"), {"id": repo.id})
                session.execute(
                    text(
                        f"INSERT INTO {TABLE} (rowid, name, description, topics, summary, readme, sig) "
                        "VALUES (:id, :name, :description, :topics, :summary, :readme, :sig)"
                    ),
                    {"id": repo.id, **fields, "sig": want[repo.id]},
                )
    if changed or gone:
        logger.info(f"Keyword index: {len(changed)} rows written, {len(gone)} removed")
    return len(changed) + len(gone)


#: Columns that say what a repo is. A match here beats a match deep in a README.
STRONG = ("name", "description", "topics")


def match_expression(terms: list[str], all_terms: bool = False, columns: tuple[str, ...] | None = None) -> str:
    """An FTS5 MATCH string. Terms are quoted so punctuation cannot break the
    syntax; joined with AND (all must appear) or OR (any); optionally limited
    to some columns."""
    quoted = []
    for t in terms:
        t = t.replace('"', "").strip()
        if t:
            quoted.append(f'"{t}"')
    expr = (" AND " if all_terms else " OR ").join(quoted)
    if columns and expr:
        expr = "{" + " ".join(columns) + "} : (" + expr + ")"
    return expr


def _run(session, expr: str, n: int) -> list[tuple[int, float]]:
    weights = ", ".join(str(WEIGHTS[c]) for c in COLUMNS) + ", 0.0"
    try:
        rows = session.execute(
            text(
                f"SELECT rowid, bm25({TABLE}, {weights}) AS score FROM {TABLE} "
                f"WHERE {TABLE} MATCH :q ORDER BY score LIMIT :n"
            ),
            {"q": expr, "n": n},
        ).all()
    except Exception as exc:  # a malformed query should not break search
        logger.warning(f"Keyword search failed for {expr!r}: {exc}")
        return []
    return [(int(r[0]), float(r[1])) for r in rows]


def keyword_search(session, terms: list[str], candidate_ids: set[int] | None = None,
                   limit: int = 200) -> list[tuple[int, float, int]]:
    """[(repo id, bm25 score, tier)] best first.

    Tiers, best first: 0 every term in the name, description or topics; 1 every
    term somewhere (README included); 2 some terms in the name, description or
    topics; 3 some terms only in the README. Within a tier rows go by bm25
    (negative: lower is better). ``candidate_ids`` restricts the result, e.g.
    to eligible repos."""
    terms = [t for t in terms if t.replace('"', "").strip()]
    if not terms:
        return []
    # Pull more than needed when filtering afterwards.
    fetch = limit if candidate_ids is None else max(limit * 10, 2000)
    plan = [(True, STRONG), (True, None), (False, STRONG), (False, None)]
    if len(terms) == 1:
        plan = [(True, STRONG), (True, None)]
    out: list[tuple[int, float, int]] = []
    seen: set[int] = set()
    for tier, (all_terms, cols) in enumerate(plan):
        if len(terms) == 1:
            tier = 0 if cols else 3
        for rid, score in _run(session, match_expression(terms, all_terms, cols), fetch):
            if rid in seen or (candidate_ids is not None and rid not in candidate_ids):
                continue
            seen.add(rid)
            out.append((rid, score, tier))
    return out[:limit]


def row_count(session) -> int:
    ensure_table(session)
    return int(session.execute(text(f"SELECT count(*) FROM {TABLE}")).scalar() or 0)
