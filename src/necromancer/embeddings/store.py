"""The Chroma collection that holds one vector per repo, keyed by GitHub id."""
from __future__ import annotations

import threading
from typing import Any, Iterable

import numpy as np

from necromancer.config import settings

_collection = None
_lock = threading.Lock()

#: Chroma refuses very large single calls; stay well under its limit.
CHUNK = 1000


def get_collection():
    global _collection
    if _collection is None:
        with _lock:
            if _collection is None:
                import chromadb
                from chromadb.config import Settings as ChromaSettings

                client = chromadb.PersistentClient(
                    path=str(settings.chroma_path),
                    settings=ChromaSettings(anonymized_telemetry=False),
                )
                _collection = client.get_or_create_collection(
                    name=settings.chroma_collection,
                    metadata={"hnsw:space": "cosine"},
                )
    return _collection


def set_collection(collection) -> None:
    """Swap the process-wide collection (tests pass an in-memory one)."""
    global _collection
    with _lock:
        _collection = collection


def _chunks(items: list, size: int = CHUNK) -> Iterable[list]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


def all_metadata(collection) -> dict[str, dict[str, Any]]:
    """{id: metadata} for every vector, read in pages."""
    out: dict[str, dict[str, Any]] = {}
    offset = 0
    while True:
        page = collection.get(include=["metadatas"], limit=CHUNK * 5, offset=offset)
        ids = page.get("ids") or []
        if not ids:
            break
        metas = page.get("metadatas") or [None] * len(ids)
        for i, m in zip(ids, metas):
            out[i] = dict(m or {})
        offset += len(ids)
        if len(ids) < CHUNK * 5:
            break
    return out


def fetch_vectors(collection, ids: list[str]) -> tuple[list[str], np.ndarray]:
    """Vectors for the given ids, in a stable order. Missing ids are left out."""
    found_ids: list[str] = []
    rows: list[np.ndarray] = []
    for chunk in _chunks(list(ids)):
        page = collection.get(ids=chunk, include=["embeddings"])
        got = page.get("ids") or []
        embs = page.get("embeddings")
        if embs is None or len(got) == 0:
            continue
        found_ids.extend(got)
        rows.append(np.asarray(embs, dtype=np.float32))
    if not rows:
        return [], np.zeros((0, settings.embedding_dim), dtype=np.float32)
    return found_ids, np.vstack(rows)


def delete_ids(collection, ids: list[str]) -> int:
    for chunk in _chunks(list(ids)):
        collection.delete(ids=chunk)
    return len(ids)


def update_metadata(collection, updates: dict[str, dict[str, Any]]) -> int:
    ids = list(updates)
    for chunk in _chunks(ids):
        collection.update(ids=chunk, metadatas=[updates[i] for i in chunk])
    return len(ids)


class MemoryCollection:
    """A tiny in-memory stand-in for a Chroma collection: the calls this
    project uses, with cosine distance. For tests and dry runs."""

    def __init__(self):
        self._vec: dict[str, np.ndarray] = {}
        self._meta: dict[str, dict] = {}
        self._doc: dict[str, str] = {}

    def count(self) -> int:
        return len(self._vec)

    def upsert(self, ids, embeddings, metadatas=None, documents=None):
        for n, i in enumerate(ids):
            self._vec[i] = np.asarray(embeddings[n], dtype=np.float32)
            if metadatas is not None:
                self._meta[i] = dict(metadatas[n] or {})
            if documents is not None:
                self._doc[i] = documents[n]

    def add(self, ids, embeddings, metadatas=None, documents=None):
        self.upsert(ids, embeddings, metadatas, documents)

    def update(self, ids, metadatas=None, embeddings=None, documents=None):
        for n, i in enumerate(ids):
            if i not in self._vec:
                continue
            if metadatas is not None:
                self._meta[i] = {**self._meta.get(i, {}), **(metadatas[n] or {})}
            if embeddings is not None:
                self._vec[i] = np.asarray(embeddings[n], dtype=np.float32)

    def delete(self, ids=None, where=None):
        for i in list(ids or []):
            self._vec.pop(i, None)
            self._meta.pop(i, None)
            self._doc.pop(i, None)

    def _match(self, meta: dict, where: dict | None) -> bool:
        if not where:
            return True
        for key, cond in where.items():
            if key == "$and":
                if not all(self._match(meta, c) for c in cond):
                    return False
                continue
            value = meta.get(key)
            if isinstance(cond, dict):
                if "$in" in cond and value not in cond["$in"]:
                    return False
                if "$eq" in cond and value != cond["$eq"]:
                    return False
            elif value != cond:
                return False
        return True

    def get(self, ids=None, where=None, include=None, limit=None, offset=None):
        include = include or ["metadatas", "documents"]
        keys = list(ids) if ids is not None else list(self._vec)
        keys = [k for k in keys if k in self._vec and self._match(self._meta.get(k, {}), where)]
        start = offset or 0
        keys = keys[start : start + limit] if limit is not None else keys[start:]
        out: dict[str, Any] = {"ids": keys}
        if "embeddings" in include:
            out["embeddings"] = np.array([self._vec[k] for k in keys]) if keys else np.zeros((0, 0))
        if "metadatas" in include:
            out["metadatas"] = [self._meta.get(k, {}) for k in keys]
        if "documents" in include:
            out["documents"] = [self._doc.get(k, "") for k in keys]
        return out

    def query(self, query_embeddings, n_results=10, where=None, include=None):
        include = include or ["metadatas", "distances"]
        keys = [k for k in self._vec if self._match(self._meta.get(k, {}), where)]
        result: dict[str, list] = {"ids": [], "distances": [], "metadatas": [], "documents": []}
        for q in query_embeddings:
            q = np.asarray(q, dtype=np.float32)
            qn = q / (np.linalg.norm(q) or 1.0)
            scored = []
            for k in keys:
                v = self._vec[k]
                scored.append((1.0 - float(np.dot(qn, v / (np.linalg.norm(v) or 1.0))), k))
            scored.sort()
            top = scored[:n_results]
            result["ids"].append([k for _, k in top])
            result["distances"].append([d for d, _ in top])
            result["metadatas"].append([self._meta.get(k, {}) for _, k in top])
            result["documents"].append([self._doc.get(k, "") for _, k in top])
        return result
