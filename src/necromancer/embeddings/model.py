"""The local embedding model, loaded once per process.

Anything with ``dim`` and ``encode(texts) -> np.ndarray`` (unit-length rows)
works as an embedder, so tests pass a fake through ``set_embedder``.
"""
from __future__ import annotations

import threading
from typing import Protocol

import numpy as np

from necromancer.config import settings


class Embedder(Protocol):
    dim: int

    def encode(self, texts: list[str]) -> np.ndarray: ...


class LocalEmbedder:
    """sentence-transformers on the CPU. Rows come back normalised, so a dot
    product is the cosine similarity."""

    def __init__(self, model_name: str | None = None, batch_size: int | None = None):
        from sentence_transformers import SentenceTransformer  # heavy import, only when needed

        name = model_name or settings.embedding_model
        if "/" not in name:
            name = f"sentence-transformers/{name}"
        try:
            # Use the cached copy without asking the Hub; download only if it is missing.
            self.model = SentenceTransformer(name, device="cpu", local_files_only=True)
        except Exception:
            self.model = SentenceTransformer(name, device="cpu")
        get_dim = getattr(self.model, "get_embedding_dimension", None) or self.model.get_sentence_embedding_dimension
        self.dim = int(get_dim() or settings.embedding_dim)
        self.batch_size = batch_size or settings.embedding_batch_size
        # torch modules are not safe to call from several threads at once.
        self._lock = threading.Lock()

    def encode(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        with self._lock:
            vectors = self.model.encode(
                list(texts),
                batch_size=self.batch_size,
                convert_to_numpy=True,
                normalize_embeddings=True,
                show_progress_bar=False,
            )
        return np.asarray(vectors, dtype=np.float32)


_embedder: Embedder | None = None
_embedder_lock = threading.Lock()


def get_embedder() -> Embedder:
    global _embedder
    if _embedder is None:
        with _embedder_lock:
            if _embedder is None:
                _embedder = LocalEmbedder()
    return _embedder


def set_embedder(embedder: Embedder | None) -> None:
    """Swap the process-wide embedder (tests use a fake; None resets)."""
    global _embedder
    with _embedder_lock:
        _embedder = embedder


def normalize_rows(vectors) -> np.ndarray:
    v = np.asarray(vectors, dtype=np.float32)
    if v.ndim == 1:
        v = v[None, :]
    norms = np.linalg.norm(v, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return v / norms


class HashEmbedder:
    """A model-free embedder: each word is hashed to a direction, a text is the
    normalised sum. Texts that share words come out close. For tests and for
    checking the plumbing without loading torch."""

    def __init__(self, dim: int = 384):
        self.dim = dim
        self.calls = 0

    def _word(self, word: str) -> np.ndarray:
        import hashlib

        seed = int.from_bytes(hashlib.md5(word.encode("utf-8")).digest()[:8], "little")
        return np.random.default_rng(seed).standard_normal(self.dim).astype(np.float32)

    def encode(self, texts: list[str]) -> np.ndarray:
        import re

        self.calls += 1
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for i, t in enumerate(texts):
            for w in re.findall(r"[a-z0-9]+", (t or "").lower()):
                out[i] += self._word(w)
        return normalize_rows(out) if len(texts) else out
