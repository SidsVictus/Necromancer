"""The embedding pipeline, with a hash embedder and an in-memory vector store
(no model, no Chroma on disk)."""
from contextlib import contextmanager

import numpy as np
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from necromancer.db.models import Base, Domain, Repo, RepoStatus
from necromancer.embeddings import model as model_mod
from necromancer.embeddings.model import HashEmbedder, normalize_rows
from necromancer.embeddings.pipeline import EMBED_TEXT_VERSION, embed_corpus, sync_metadata
from necromancer.embeddings.store import MemoryCollection, all_metadata, fetch_vectors


@pytest.fixture
def factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)

    @contextmanager
    def get_session():
        s = Session()
        try:
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise
        finally:
            s.close()

    yield get_session
    engine.dispose()


def _add(factory, n=5, **extra):
    with factory() as s:
        for i in range(n):
            s.add(Repo(github_id=1000 + i, full_name=f"o/repo{i}", description=f"tool number {i}",
                       language="Python", stars=10 + i, status=RepoStatus.MAINTAINED,
                       readme=f"# repo{i}\n\nThis project parses things of kind {i} quickly and well.", **extra))


def test_embeds_rows_without_vectors_and_links_them(factory):
    _add(factory)
    coll, emb = MemoryCollection(), HashEmbedder()
    stats = embed_corpus(embedder=emb, collection=coll, session_factory=factory, batch_size=2)
    assert stats.embedded == 5 and coll.count() == 5
    with factory() as s:
        assert all(r.embedding_id == str(r.github_id) for r in s.query(Repo))
    meta = all_metadata(coll)["1000"]
    assert meta["language"] == "Python" and meta["status"] == "MAINTAINED" and meta["stars"] == 10
    assert meta["domain"] == "" and meta["tv"] == EMBED_TEXT_VERSION


def test_second_run_does_nothing(factory):
    _add(factory)
    coll, emb = MemoryCollection(), HashEmbedder()
    embed_corpus(embedder=emb, collection=coll, session_factory=factory)
    calls = emb.calls
    stats = embed_corpus(embedder=emb, collection=coll, session_factory=factory)
    assert stats.needed == 0 and emb.calls == calls


def test_changed_text_is_re_embedded(factory):
    _add(factory)
    coll, emb = MemoryCollection(), HashEmbedder()
    embed_corpus(embedder=emb, collection=coll, session_factory=factory)
    with factory() as s:
        s.query(Repo).filter(Repo.github_id == 1002).one().summary = "Now it has an LLM summary."
    stats = embed_corpus(embedder=emb, collection=coll, session_factory=factory)
    assert stats.embedded == 1 and stats.reasons == {"text changed": 1}


def test_force_re_embeds_everything(factory):
    _add(factory)
    coll, emb = MemoryCollection(), HashEmbedder()
    embed_corpus(embedder=emb, collection=coll, session_factory=factory)
    stats = embed_corpus(force=True, embedder=emb, collection=coll, session_factory=factory)
    assert stats.embedded == 5 and stats.reasons == {"forced": 5}


def test_old_recipe_vectors_are_replaced(factory):
    _add(factory, n=2)
    coll = MemoryCollection()
    coll.upsert(ids=["1000"], embeddings=[[1.0] * 384], metadatas=[{"full_name": "o/repo0"}])
    with factory() as s:
        s.execute(text("UPDATE repos SET embedding_id = '1000' WHERE github_id = 1000"))
    stats = embed_corpus(embedder=HashEmbedder(), collection=coll, session_factory=factory)
    assert stats.reasons == {"old text recipe": 1, "no vector": 1}


def test_limit_and_resume(factory):
    _add(factory, n=6)
    coll, emb = MemoryCollection(), HashEmbedder()
    first = embed_corpus(limit=4, embedder=emb, collection=coll, session_factory=factory)
    second = embed_corpus(embedder=emb, collection=coll, session_factory=factory)
    assert first.embedded == 4 and second.embedded == 2 and coll.count() == 6


def test_orphans_removed_and_missing_vectors_unlinked(factory):
    _add(factory, n=3)
    coll, emb = MemoryCollection(), HashEmbedder()
    embed_corpus(embedder=emb, collection=coll, session_factory=factory)
    coll.upsert(ids=["999999"], embeddings=[[0.5] * 384], metadatas=[{}])  # no such repo
    coll.delete(ids=["1001"])                                               # vector lost
    stats = embed_corpus(embedder=emb, collection=coll, session_factory=factory)
    assert stats.orphans_removed == 1 and stats.links_cleared == 1 and stats.embedded == 1
    assert sorted(all_metadata(coll)) == ["1000", "1001", "1002"]


def test_metadata_follows_status_and_domain(factory):
    _add(factory, n=2)
    coll = MemoryCollection()
    embed_corpus(embedder=HashEmbedder(), collection=coll, session_factory=factory)
    with factory() as s:
        d = Domain(cluster_id=0, name="Parsers", slug="parsers")
        s.add(d)
        s.flush()
        r = s.query(Repo).filter(Repo.github_id == 1000).one()
        r.domain_id, r.status = d.id, RepoStatus.DEAD
    assert sync_metadata(factory, coll) == 1
    meta = all_metadata(coll)["1000"]
    assert meta["domain"] == "parsers" and meta["status"] == "DEAD"


def test_fetch_vectors_keeps_order_and_skips_missing():
    coll = MemoryCollection()
    coll.upsert(ids=["a", "b"], embeddings=[[1, 0], [0, 1]], metadatas=[{}, {}])
    keys, vecs = fetch_vectors(coll, ["b", "zzz", "a"])
    assert keys == ["b", "a"] and vecs.shape == (2, 2)


def test_hash_embedder_is_normalised_and_word_based():
    e = HashEmbedder()
    v = e.encode(["fast json parser", "json parser fast", "garden hose"])
    assert np.allclose(np.linalg.norm(v, axis=1), 1.0, atol=1e-5)
    assert v[0] @ v[1] > 0.99 and v[0] @ v[2] < 0.5


def test_get_embedder_is_a_process_singleton():
    fake = HashEmbedder()
    model_mod.set_embedder(fake)
    try:
        assert model_mod.get_embedder() is fake and model_mod.get_embedder() is fake
    finally:
        model_mod.set_embedder(None)


def test_normalize_rows_handles_zero_vectors():
    out = normalize_rows([[0.0, 0.0], [3.0, 4.0]])
    assert np.allclose(out[1], [0.6, 0.8]) and np.allclose(out[0], [0, 0])


def test_nim_provider_is_gone():
    import necromancer.embeddings.pipeline as p

    assert not hasattr(p, "EmbeddingProvider")
