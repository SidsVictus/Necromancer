"""Embed repos into Chroma and keep Chroma and ``repos.embedding_id`` in step.

A row needs a (new) vector when it has none, when its vector is missing from
Chroma, when the text recipe changed (``EMBED_TEXT_VERSION``), or when the
fields that feed the text changed (the ``sig`` stored with the vector). Work
is committed batch by batch, so an interrupted run picks up where it stopped.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Callable

from loguru import logger
from sqlalchemy import func, select, text

from necromancer.config import settings
from necromancer.db.models import Domain, Repo
from necromancer.embeddings import store
from necromancer.embeddings.model import Embedder, get_embedder
from necromancer.embeddings.text import compose_embedding_text

#: Bump when compose_embedding_text changes in a way that should re-embed everything.
EMBED_TEXT_VERSION = 2


@dataclass
class EmbedStats:
    total_rows: int = 0
    needed: int = 0
    embedded: int = 0
    orphans_removed: int = 0
    links_cleared: int = 0
    metadata_updated: int = 0
    reasons: dict[str, int] = field(default_factory=dict)


def _status(value) -> str:
    return value.value if hasattr(value, "value") else str(value or "")


def text_signature(description, topics, summary, readme_len) -> str:
    """Cheap fingerprint of the fields that feed the embedding text, computed
    without reading the README itself."""
    raw = f"{len(description or '')}|{topics or ''}|{summary or ''}|{readme_len or 0}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def vector_metadata(repo: Repo, domain_slug: str | None, sig: str) -> dict:
    # Chroma metadata cannot hold None.
    return {
        "full_name": repo.full_name,
        "language": repo.language or "",
        "status": _status(repo.status),
        "stars": int(repo.stars or 0),
        "domain": domain_slug or "",
        "sig": sig,
        "tv": EMBED_TEXT_VERSION,
    }


def _domain_slugs(session) -> dict[int, str]:
    return {d.id: (d.slug or "") for d in session.query(Domain).all()}


def reconcile(session_factory, collection, metas: dict[str, dict] | None = None) -> tuple[int, int]:
    """Remove vectors whose repo is gone, and clear ``embedding_id`` on rows
    whose vector is missing. Returns (orphans removed, links cleared)."""
    metas = store.all_metadata(collection) if metas is None else metas
    with session_factory() as session:
        rows = session.execute(select(Repo.id, Repo.github_id, Repo.embedding_id)).all()
        known = {str(r.github_id) for r in rows}
        orphans = [i for i in metas if i not in known]
        if orphans:
            store.delete_ids(collection, orphans)
            for i in orphans:
                metas.pop(i, None)
        stale = [r.id for r in rows if r.embedding_id and r.embedding_id not in metas]
        for start in range(0, len(stale), 900):
            marks = ",".join(str(int(i)) for i in stale[start : start + 900])
            session.execute(text(f"UPDATE repos SET embedding_id = NULL WHERE id IN ({marks})"))
    if orphans or stale:
        logger.info(f"Reconciled: {len(orphans)} orphan vectors removed, {len(stale)} rows unlinked")
    return len(orphans), len(stale)


def plan(session_factory, metas: dict[str, dict], force: bool) -> tuple[list[int], dict[str, int], int]:
    """Which repo ids need embedding, and why."""
    reasons: dict[str, int] = {}
    todo: list[int] = []
    with session_factory() as session:
        rows = session.execute(
            select(
                Repo.id, Repo.github_id, Repo.embedding_id, Repo.description, Repo.topics,
                Repo.summary, func.length(Repo.readme).label("readme_len"),
            ).order_by(Repo.id)
        ).all()
    for r in rows:
        reason = None
        meta = metas.get(str(r.github_id))
        if force:
            reason = "forced"
        elif not r.embedding_id or meta is None:
            reason = "no vector"
        elif meta.get("tv") != EMBED_TEXT_VERSION:
            reason = "old text recipe"
        elif meta.get("sig") != text_signature(r.description, r.topics, r.summary, r.readme_len):
            reason = "text changed"
        if reason:
            todo.append(r.id)
            reasons[reason] = reasons.get(reason, 0) + 1
    return todo, reasons, len(rows)


def embed_corpus(
    *,
    force: bool = False,
    limit: int | None = None,
    batch_size: int | None = None,
    embedder: Embedder | None = None,
    collection=None,
    session_factory: Callable | None = None,
    on_batch: Callable[[int, int], None] | None = None,
) -> EmbedStats:
    """Embed every row that needs it. Safe to stop and re-run."""
    if session_factory is None:
        from necromancer.db.session import get_session as session_factory
    collection = collection if collection is not None else store.get_collection()
    batch_size = batch_size or max(16, settings.embedding_batch_size * 2)
    stats = EmbedStats()

    metas = store.all_metadata(collection)
    stats.orphans_removed, stats.links_cleared = reconcile(session_factory, collection, metas)
    todo, stats.reasons, stats.total_rows = plan(session_factory, metas, force)
    if limit is not None:
        todo = todo[: max(0, limit)]
    stats.needed = len(todo)
    if not todo:
        stats.metadata_updated = sync_metadata(session_factory, collection)
        return stats

    embedder = embedder or get_embedder()
    for start in range(0, len(todo), batch_size):
        ids = todo[start : start + batch_size]
        with session_factory() as session:
            slugs = _domain_slugs(session)
            repos = session.query(Repo).filter(Repo.id.in_(ids)).order_by(Repo.id).all()
            texts, keys, metadatas = [], [], []
            for repo in repos:
                doc = compose_embedding_text(repo) or repo.full_name
                sig = text_signature(
                    repo.description, repo.topics, repo.summary, len(repo.readme or "") or None
                )
                texts.append(doc)
                keys.append(str(repo.github_id))
                metadatas.append(vector_metadata(repo, slugs.get(repo.domain_id), sig))
            vectors = embedder.encode(texts)
            collection.upsert(ids=keys, embeddings=[v.tolist() for v in vectors], metadatas=metadatas, documents=texts)
            # Plain SQL so repos.updated_at is left alone: embedding is not an edit.
            session.expunge_all()
            for repo_id, key in zip([r.id for r in repos], keys):
                session.execute(
                    text("UPDATE repos SET embedding_id = :k WHERE id = :id"), {"k": key, "id": repo_id}
                )
        stats.embedded += len(repos)
        if on_batch:
            on_batch(stats.embedded, stats.needed)
    stats.metadata_updated = sync_metadata(session_factory, collection)
    return stats


def sync_metadata(session_factory, collection) -> int:
    """Bring status, stars, language and domain in Chroma up to date with the
    database. Only rows that differ are written."""
    metas = store.all_metadata(collection)
    if not metas:
        return 0
    updates: dict[str, dict] = {}
    with session_factory() as session:
        slugs = _domain_slugs(session)
        rows = session.execute(
            select(Repo.github_id, Repo.full_name, Repo.language, Repo.status, Repo.stars, Repo.domain_id)
        ).all()
    for r in rows:
        key = str(r.github_id)
        meta = metas.get(key)
        if meta is None:
            continue
        want = {
            "full_name": r.full_name,
            "language": r.language or "",
            "status": _status(r.status),
            "stars": int(r.stars or 0),
            "domain": slugs.get(r.domain_id, "") if r.domain_id else "",
        }
        if any(meta.get(k) != v for k, v in want.items()):
            updates[key] = {**meta, **want}
    if updates:
        store.update_metadata(collection, updates)
    return len(updates)
