"""Dynamic domains: clustering, naming, identity across rebuilds, storage."""
import json
import random
from contextlib import contextmanager
from datetime import datetime

import numpy as np
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from necromancer.clustering import cluster as C
from necromancer.clustering import naming as N
from necromancer.clustering.domains import (
    assign_unplaced,
    build_domains,
    format_report,
    match_previous,
    merge_script_clusters,
    rename_domain,
)
from necromancer.db.models import Base, DailyFeed, Domain, Repo, RepoStatus
from necromancer.embeddings.model import HashEmbedder
from necromancer.embeddings.pipeline import embed_corpus
from necromancer.embeddings.store import MemoryCollection

TOPICS = {
    "kube": "kubernetes operator cluster helm controller pods deployment",
    "music": "music player audio playlist songs spotify album",
    "pdf": "pdf document extract parser pages text ocr",
    "bot": "discord bot chat commands server moderation slash",
}


def blobs(k=5, per=60, dim=384, spread=0.35, seed=0):
    rng = np.random.default_rng(seed)
    centres = rng.standard_normal((k, dim))
    X = np.vstack([c + spread * np.linalg.norm(c) / np.sqrt(dim) * rng.standard_normal((per, dim)) * 3 for c in centres])
    labels = np.repeat(np.arange(k), per)
    return X.astype(np.float32), labels


def test_base_min_cluster_size_grows_with_corpus():
    assert C.base_min_cluster_size(300) == 5
    assert 10 <= C.base_min_cluster_size(5000) <= 20
    assert 60 <= C.base_min_cluster_size(200_000) <= 120


def test_cluster_vectors_recovers_planted_groups():
    X, truth = blobs()
    res = C.cluster_vectors(X)
    assert res.metrics["assigned_share"] > 0.8
    found = res.labels[res.labels >= 0]
    assert 4 <= len(np.unique(found)) <= 8
    # Each found cluster is dominated by one planted group.
    for c in np.unique(found):
        members = truth[res.labels == c]
        assert np.bincount(members).max() / len(members) > 0.9
    assert res.sweep and all("score" in row for row in res.sweep)


def test_tiny_corpus_gives_no_domains():
    X, _ = blobs(k=1, per=5)
    res = C.cluster_vectors(X)
    assert (res.labels < 0).all()


def test_split_large_breaks_up_an_oversized_cluster():
    X, truth = blobs(k=4, per=50)
    Xc = C.centre(X)
    labels = np.zeros(len(X), dtype=int)  # pretend HDBSCAN lumped everything together
    out = C.split_large(Xc, labels, max_size=60, p=C.Params(8, 10, 3))
    sizes = np.bincount(out[out >= 0])
    assert sizes.max() <= 60 and len(sizes) >= 4


def test_merge_close_joins_duplicates_only():
    X, truth = blobs(k=3, per=40)
    Xc = C.centre(X)
    labels = truth.copy()
    labels[:20] = 9  # split group 0 in two halves: the halves are the same topic
    out = C.merge_close(Xc, labels, max_size=1000)
    assert len(np.unique(out)) == 3


def test_assign_noise_uses_each_cluster_spread():
    X, truth = blobs(k=3, per=40)
    Xc = C.centre(X)
    labels = truth.copy()
    labels[::5] = -1
    far = C.normalize(np.random.default_rng(5).standard_normal((1, X.shape[1])))
    Xc2 = np.vstack([Xc, far])
    labels2 = np.append(labels, -1)
    out = C.assign_noise(Xc2, labels2, percentile=5)
    placed = out[:-1] >= 0
    assert (out[:-1][placed] == truth[placed]).all()   # nobody lands in the wrong group
    assert placed.mean() > 0.9                         # most leftovers find a home
    assert out[-1] == -1  # an unrelated point stays without a domain


def _docs_for(labels, seed=0):
    rng = random.Random(seed)
    words = list(TOPICS.values())
    docs = []
    for lab in labels:
        topic = words[lab].split()
        docs.append(" ".join(rng.sample(topic, 4)) + " " + " ".join(f"filler{rng.randint(0, 9999)}" for _ in range(3)))
    return docs


def test_ctfidf_finds_each_clusters_words():
    labels = np.repeat(np.arange(4), 30)
    words = N.ctfidf(_docs_for(labels), labels)
    for c, topic in enumerate(TOPICS.values()):
        assert words[c].terms[0] in topic.split()
        assert all(w.split()[0] in topic.split() for w in words[c].terms[:3])


def test_names_are_short_title_case_and_unique():
    labels = np.repeat(np.arange(4), 30)
    words = N.ctfidf(_docs_for(labels), labels)
    taken: set[str] = set()
    names = [N.make_name(words[c], taken) for c in range(4)]
    assert len(set(names)) == 4
    for name in names:
        assert 2 <= len(name.split()) <= 4
        assert all(w[0].isupper() or w in ("and",) or not w[0].isalpha() for w in name.split())
    # Same words twice still give distinct names.
    again = N.make_name(words[0], taken)
    assert again.lower() not in {n.lower() for n in names}


def test_slugs_unique_and_clean():
    taken: set[str] = set()
    assert N.unique_slug("Home Assistant & IoT!", taken) == "home-assistant-iot"
    assert N.unique_slug("Home Assistant & IoT!", taken) == "home-assistant-iot-2"


def test_generic_words_never_name_a_cluster():
    labels = np.array([0] * 20 + [1] * 20)
    docs = ["a simple fast library tool for python projects " + d for d in _docs_for(labels)]
    words = N.ctfidf(docs, labels)
    for w in words.values():
        assert not {"simple", "fast", "library", "tool", "python"} & set(" ".join(w.terms[:5]).split())


def test_phrases_only_from_adjacent_words():
    assert "progressive server" not in N.analyze("A progressive Node.js framework for server apps")
    assert "home assistant" in N.analyze("Integration for Home Assistant users")


def test_script_detection_and_merge():
    assert N.script_of("基于 AI 的智能代码审查与分析机器人，具备主动探索代码库的能力，支持多种语言") == "Chinese"
    assert N.script_of("A plain English description of a parser") is None
    labels = np.array([0] * 5 + [1] * 5 + [2] * 5)
    scripts = ["Chinese"] * 10 + [None] * 5
    merged, names = merge_script_clusters(labels, scripts)
    assert len(np.unique(merged)) == 2 and list(names.values()) == ["Chinese"]


def test_match_previous_keeps_identity_when_corpus_grows():
    X, truth = blobs(k=3, per=40)
    Xc = C.centre(X)
    old = {101: np.where(truth == 0)[0][:15], 102: np.where(truth == 1)[0][:15]}
    new = {0: np.where(truth == 1)[0], 1: np.where(truth == 0)[0], 2: np.where(truth == 2)[0]}
    m = match_previous(new, old, Xc)
    assert m[0][0] == 102 and m[1][0] == 101 and 2 not in m


# --- End to end on a throwaway database ------------------------------------------

@pytest.fixture
def factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'd.db'}")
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


def _seed(factory, per=40, start=0):
    rng = random.Random(start)
    with factory() as s:
        n = start
        for key, topic in TOPICS.items():
            for _ in range(per):
                words = rng.sample(topic.split(), 5)
                s.add(Repo(
                    github_id=10_000 + n, full_name=f"o{n}/{key}{n}", language=rng.choice(["Go", "Rust", "Python"]),
                    description=" ".join(words), topics=json.dumps(words[:2]),
                    status=RepoStatus.MAINTAINED if n % 3 else RepoStatus.UNKNOWN,
                ))
                n += 1


def test_build_store_rebuild_and_rename(factory):
    _seed(factory)
    coll = MemoryCollection()
    embed_corpus(embedder=HashEmbedder(), collection=coll, session_factory=factory)
    first = build_domains(session_factory=factory, collection=coll)
    assert 3 <= len(first.domains) <= 8
    with factory() as s:
        doms = s.query(Domain).all()
        assert len({d.slug for d in doms}) == len(doms) and len({d.name for d in doms}) == len(doms)
        for d in doms:
            assert d.repo_count == s.query(Repo).filter(Repo.domain_id == d.id).count()
            assert 0 < d.eligible_count <= d.repo_count
            assert json.loads(d.keywords) and d.blurb and d.name_source == "auto"
        before = {d.id: (d.slug, d.name) for d in doms}
        target = doms[0].slug

    assert rename_domain(target, "Hand Picked Name", "Chosen by a person.", session_factory=factory)
    second = build_domains(session_factory=factory, collection=coll)
    assert second.kept == len(before) and second.created == 0
    with factory() as s:
        after = {d.id: (d.slug, d.name) for d in s.query(Domain)}
        renamed = s.query(Domain).filter(Domain.slug == target).one()
        assert renamed.name == "Hand Picked Name" and renamed.name_source == "manual"
        assert renamed.blurb == "Chosen by a person."
    assert set(after) == set(before)
    assert all(after[i][0] == before[i][0] for i in before)


def test_rebuild_clears_references_to_retired_domains(factory):
    _seed(factory, per=30)
    coll = MemoryCollection()
    embed_corpus(embedder=HashEmbedder(), collection=coll, session_factory=factory)
    with factory() as s:
        junk = Domain(cluster_id=99, name="With")
        s.add(junk)
        s.flush()
        repo = s.query(Repo).first()
        s.add(DailyFeed(date=datetime(2026, 1, 1), repo_id=repo.id, rank=1, domain_id=junk.id))
        # A repo with no vector still pointing at the junk domain.
        s.add(Repo(github_id=1, full_name="x/y", domain_id=junk.id))
    build_domains(session_factory=factory, collection=coll)
    with factory() as s:
        assert s.query(Domain).filter(Domain.name == "With").count() == 0
        assert s.query(Repo).filter(Repo.full_name == "x/y").one().domain_id is None
        assert s.query(DailyFeed).one().domain_id is None


def test_dry_run_writes_nothing(factory):
    _seed(factory, per=30)
    coll = MemoryCollection()
    embed_corpus(embedder=HashEmbedder(), collection=coll, session_factory=factory)
    report = build_domains(session_factory=factory, collection=coll, dry_run=True)
    assert report.domains
    with factory() as s:
        assert s.query(Domain).count() == 0


def test_new_arrivals_are_placed_without_reclustering(factory):
    _seed(factory, per=30)
    coll = MemoryCollection()
    emb = HashEmbedder()
    embed_corpus(embedder=emb, collection=coll, session_factory=factory)
    build_domains(session_factory=factory, collection=coll)
    with factory() as s:
        before = s.query(Domain).count()
    _seed(factory, per=3, start=500)
    embed_corpus(embedder=emb, collection=coll, session_factory=factory)
    placed, _left = assign_unplaced(session_factory=factory, collection=coll)
    assert placed >= 6
    with factory() as s:
        assert s.query(Domain).count() == before


def test_report_lists_domains_and_samples(factory):
    _seed(factory, per=30)
    coll = MemoryCollection()
    embed_corpus(embedder=HashEmbedder(), collection=coll, session_factory=factory)
    build = build_domains(session_factory=factory, collection=coll)
    text = format_report(factory, coll, build=build)
    assert "Domains:" in text and "Silhouette" in text and "Sweep" in text
    for d in build.domains:
        assert d.name in text
    assert text.count("     - ") >= len(build.domains)
