"""Hybrid search: query reading, the keyword index and the service, with a hash
embedder and an in-memory vector store."""
import json
from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from necromancer.db.models import Base, Domain, Repo, RepoStatus
from necromancer.embeddings import model as model_mod
from necromancer.embeddings import store
from necromancer.embeddings.model import HashEmbedder
from necromancer.embeddings.pipeline import embed_corpus
from necromancer.embeddings.store import MemoryCollection
from necromancer.search import fts, service
from necromancer.search.query import parse_query, terms_of


# --- Query reading -------------------------------------------------------------------

def test_language_after_a_preposition_becomes_a_filter():
    p = parse_query("http client in rust")
    assert p.languages == ["Rust"] and p.text == "http client" and p.terms == ["http", "client"]


def test_bare_language_name_counts_but_go_alone_does_not():
    assert parse_query("python arbitrary precision math").languages == ["Python"]
    assert parse_query("go to definition plugin").languages == []
    assert parse_query("job queue for node").languages == ["JavaScript", "TypeScript"]


def test_query_that_is_only_a_language_is_kept_as_typed():
    p = parse_query("rust")
    assert p.languages == [] and p.text == "rust"


def test_filler_words_are_not_keywords():
    assert terms_of("I need a simple library to split chinese text into words") == ["split", "chinese", "text", "words"]


# --- Throwaway corpus ----------------------------------------------------------------

CORPUS = [
    # full_name, language, status, description, topics, readme
    ("ada/mpmath", "Python", RepoStatus.MAINTAINED, "Arbitrary precision floating point arithmetic",
     ["math", "bignum"], "mpmath is a library for real and complex floating point arithmetic with arbitrary precision."),
    ("bob/jieba-rs", "Rust", RepoStatus.COMPLETE, "Chinese word segmentation",
     ["chinese", "segmentation"], "Split chinese text into words using a prefix dictionary and a hidden Markov model."),
    ("cy/bee-queue", "JavaScript", RepoStatus.MAINTAINED, "A simple fast job queue backed by Redis",
     ["queue", "redis", "jobs"], "Bee-Queue runs background jobs in Node.js with Redis as the store."),
    ("dee/protobuf", "C++", RepoStatus.MAINTAINED, "Protocol buffers serialization format",
     ["protobuf", "serialization"], "Protocol buffers are a language-neutral way of serializing structured data."),
    ("eve/old-queue", "JavaScript", RepoStatus.DEAD, "Job queue backed by Redis, abandoned",
     ["queue", "redis"], "Background job queue for Node.js with Redis. No longer maintained."),
    ("fay/imgdupe", "Python", RepoStatus.MAINTAINED, "Find near duplicate images with perceptual hashing",
     ["images", "hashing"], "Scans folders and finds near duplicate images using perceptual hashes."),
    ("gus/rq-lite", "Python", RepoStatus.MAINTAINED, "Background job queue for Python on Redis",
     ["queue", "redis"], "Run background jobs from Python with a small Redis queue."),
]


@pytest.fixture
def corpus(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 's.db'}")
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

    with get_session() as s:
        dom = Domain(cluster_id=0, name="Job Queues", slug="job-queues")
        s.add(dom)
        s.flush()
        for i, (name, lang, status, desc, topics, readme) in enumerate(CORPUS):
            s.add(Repo(github_id=500 + i, full_name=name, language=lang, status=status, description=desc,
                       topics=json.dumps(topics), readme=f"# {name}\n\n{readme}", stars=1000 - i,
                       domain_id=dom.id if "queue" in name else None))

    coll = MemoryCollection()
    emb = HashEmbedder()
    embed_corpus(embedder=emb, collection=coll, session_factory=get_session)
    model_mod.set_embedder(emb)
    store.set_collection(coll)
    service.configure(get_session)
    yield get_session
    service.configure(None)
    store.set_collection(None)
    model_mod.set_embedder(None)
    engine.dispose()


def names(hits):
    return [h["repo"]["full_name"] for h in hits]


def test_fts_sync_is_incremental(corpus):
    with corpus() as s:
        assert fts.row_count(s) == 0
    assert fts.sync_fts(corpus) == len(CORPUS)
    assert fts.sync_fts(corpus) == 0
    with corpus() as s:
        s.query(Repo).filter(Repo.full_name == "ada/mpmath").one().description = "Bigger numbers"
    assert fts.sync_fts(corpus) == 1


def test_keyword_search_prefers_rows_with_every_word(corpus):
    fts.sync_fts(corpus)
    with corpus() as s:
        hits = fts.keyword_search(s, ["chinese", "segmentation"])
        top = s.get(Repo, hits[0][0]).full_name
        assert top == "bob/jieba-rs"
        assert fts.keyword_search(s, ['"; DROP TABLE', "x"]) is not None  # odd input does not raise


def test_search_finds_the_obvious_repo(corpus):
    hits = service.search_repos("split chinese text into words")
    assert names(hits)[0] == "bob/jieba-rs"
    assert 0 < hits[0]["score"] <= 1
    assert "chinese" in hits[0]["why"].lower()


def test_dead_repos_never_show_up(corpus):
    hits = service.search_repos("background job queue redis", limit=20)
    assert "eve/old-queue" not in names(hits)
    assert {"cy/bee-queue", "gus/rq-lite"} <= set(names(hits))


def test_language_hint_in_the_query_filters(corpus):
    hits = service.search_repos("background job queue for python")
    assert hits and all(h["repo"]["language"] == "Python" for h in hits)
    assert names(hits)[0] == "gus/rq-lite"


def test_explicit_language_and_domain_filters(corpus):
    assert names(service.search_repos("queue", language="javascript")) == ["cy/bee-queue"]
    hits = service.search_repos("redis", domain="job-queues")
    assert names(hits) == ["cy/bee-queue"]  # old-queue is in the domain too, but dead
    assert all(h["repo"]["domain"] == "job-queues" for h in hits)
    assert service.search_repos("redis", domain="no-such-domain") == []


def test_exact_name_comes_first(corpus):
    hits = service.search_repos("protobuf")
    assert names(hits)[0] == "dee/protobuf"


def test_stars_do_not_decide_the_order(corpus):
    # Give the weaker match a huge star count: the order must not change.
    with corpus() as s:
        s.execute(text("UPDATE repos SET stars = 10000000 WHERE full_name = 'ada/mpmath'"))
    assert names(service.search_repos("split chinese text into words"))[0] == "bob/jieba-rs"


def test_empty_query_returns_nothing(corpus):
    assert service.search_repos("   ") == []


def test_similar_repos_excludes_itself_and_dead_ones(corpus):
    sims = service.similar_repos("cy/bee-queue", limit=3)
    full = [r["full_name"] for r in sims]
    assert "cy/bee-queue" not in full and "eve/old-queue" not in full
    assert full[0] == "gus/rq-lite"
    assert service.similar_repos("nobody/nothing") == []


def test_fallback_public_shape(corpus):
    with corpus() as s:
        repo = s.query(Repo).filter(Repo.full_name == "ada/mpmath").one()
        out = service._fallback_public(repo, None)
    assert out["full_name"] == "ada/mpmath" and out["url"] == "https://github.com/ada/mpmath"
    assert out["status"] == "MAINTAINED" and out["topics"] == ["math", "bignum"]


def test_relevance_needs_meaning_or_most_of_the_words():
    assert service.relevance(0.1, 1.0, 1.0, False) >= service.MIN_RELEVANCE      # every word in the name or description
    assert service.relevance(0.7, 0.0, 0.0, False) >= service.MIN_RELEVANCE      # close in meaning, no shared words
    assert service.relevance(0.35, 0.67, 1.0, False) < service.relevance(0.35, 1.0, 1.0, False)
    assert service.relevance(0.2, 0.34, 0.5, False) < service.MIN_RELEVANCE       # one common word of three
    assert service.relevance(0.0, 0.0, 0.0, True) == 1.0


def test_matches_in_name_description_or_topics_rank_first(corpus):
    fts.sync_fts(corpus)
    with corpus() as s:
        hits = fts.keyword_search(s, ["perceptual", "hashing"])
        tiers = {s.get(Repo, rid).full_name: tier for rid, _score, tier in hits}
    assert tiers["fay/imgdupe"] == 0


def test_unrelated_query_returns_nothing_rather_than_padding(corpus):
    assert service.search_repos("tiling window manager for wayland") == []
    hits = service.search_repos("job queue", limit=10)
    assert hits and len(hits) < len(CORPUS)
    assert all(h["score"] >= service.MIN_RELEVANCE for h in hits)
