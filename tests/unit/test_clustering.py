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
    measure_threshold,
    propose_names,
    refine,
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
        assert 1 <= len(name.split()) <= 4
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


def _words(terms, supports, n=40, seed=0):
    """Hand-made ClusterWords: term i used by a random share supports[i] of n members."""
    rng = np.random.default_rng(seed)
    members = [rng.random(n) < sup for sup in supports]
    scores = [1.0 - 0.05 * i for i in range(len(terms))]
    return N.ClusterWords(list(terms), scores, [float(m.mean()) for m in members], members)


def test_one_dominant_term_is_the_name():
    w = _words(["kubernetes", "cluster", "operator"], [0.9, 0.3, 0.25])
    assert N.name_candidates(w)[0] == "Kubernetes"


def test_filler_words_never_name_a_cluster():
    w = _words(["runtime", "api", "numpy", "quantum"], [0.9, 0.8, 0.4, 0.35])
    names = N.name_candidates(w)
    assert names and all(not {"Runtime", "API"} & set(n.split()) for n in names)
    assert "Numpy and Quantum" not in names  # two strong words that do not go together


def test_kinds_of_thing_read_as_plurals():
    assert N.display_name("terraform provider") == "Terraform Providers"
    assert N.display_name("iptv") == "IPTV"
    assert N.display_name("home assistant") == "Home Assistant"


def test_pair_only_when_related():
    idx = np.arange(40)
    a, b = idx < 26, (idx >= 10) & (idx < 36)  # overlap in 16 repos, and each covers some the other misses
    w = N.ClusterWords(["proxy", "vpn"], [1.0, 0.95], [float(a.mean()), float(b.mean())], [a, b])
    assert any(" and " in n for n in N.name_candidates(w))


def test_script_detection():
    assert N.script_of("基于 AI 的智能代码审查与分析机器人，具备主动探索代码库的能力，支持多种语言") == "Chinese"
    assert N.script_of("A plain English description of a parser") is None


def test_refine_dissolves_language_groups_and_merges_same_names():
    X, truth = blobs(k=4, per=30)
    Xc = C.centre(X)
    labels = truth.copy()
    docs = _docs_for(np.where(truth == 3, 0, truth))  # group 3 reads like group 0
    scripts = [None] * len(labels)
    for i in np.where(truth == 2)[0]:
        scripts[i] = "Chinese"
    out = refine(Xc, labels, docs, scripts, min_size=5)
    assert (out.labels[truth == 2] == -1).all()
    assert any("Chinese-language" in line for line in out.log)
    # Groups 0 and 3 want the same name but sit apart: kept apart, not merged.
    assert out.labels[truth == 0][0] != out.labels[truth == 3][0]


def test_refine_merges_same_name_when_centres_agree():
    X, truth = blobs(k=4, per=30)  # a topic word in over 30% of repos is dropped as too common
    Xc = C.centre(X)
    labels = truth.copy()
    labels[truth == 0] = np.where(np.arange((truth == 0).sum()) % 2 == 0, 0, 7)  # one topic cut in two
    rng = random.Random(1)
    docs = [d if t else f"kubernetes x{rng.randint(0, 9999)} y{rng.randint(0, 9999)}"
            for d, t in zip(_docs_for(truth), truth)]
    out = refine(Xc, labels, docs, [None] * len(labels), min_size=5)
    assert len(np.unique(out.labels[truth == 0])) == 1
    assert any(line.startswith("merged") for line in out.log)


def test_vague_cluster_is_dissolved():
    X, truth = blobs(k=2, per=30)
    Xc = C.centre(X)
    rng = random.Random(3)
    docs = _docs_for(truth)
    for i in np.where(truth == 1)[0]:
        docs[i] = " ".join(f"word{rng.randint(0, 99999)}" for _ in range(6))  # nothing shared
    out = refine(Xc, truth.copy(), docs, [None] * len(truth), min_size=5)
    assert (out.labels[truth == 1] == -1).all() and (out.labels[truth == 0] >= 0).all()


def test_neighbour_vote_places_near_and_doubts_far():
    X, truth = blobs(k=3, per=40)
    Xc = C.centre(X)
    labels = truth.copy()
    labels[::4] = -1
    far = C.normalize(np.random.default_rng(9).standard_normal((1, X.shape[1])))
    Xc2 = np.vstack([Xc, far])
    labels2 = np.append(labels, -1)
    best, conf = C.neighbour_vote(Xc2, labels2)
    left = np.where(labels2[:-1] < 0)[0]
    assert (best[left] == truth[left]).all()
    assert conf[-1] < conf[left].min()


def test_measure_threshold_stops_where_members_stop_belonging():
    X, truth = blobs(k=3, per=60)
    Xc = C.centre(X)
    labels = truth.copy()
    labels[::3] = -1
    docs = _docs_for(truth)
    words = N.ctfidf(docs, labels)
    threshold, table, refs = measure_threshold(Xc, labels, docs, words)
    assert refs["member_rate"] > refs["random_rate"]
    assert table and table[0]["taken"]
    assert threshold <= table[0]["from"]


def test_family_members_get_telling_apart_names():
    X, truth = blobs(k=2, per=30)
    Xc = C.centre(X)
    labels = truth.copy()
    rng = random.Random(0)
    docs = []
    for lab in labels:
        extra = "scheduling scheduler nodes" if lab else "helm charts releases"
        docs.append("kubernetes cluster " + " ".join(rng.sample(extra.split(), 2)) + f" x{rng.randint(0, 9999)}")
    words = N.ctfidf(docs, labels)
    split = [("Kubernetes", [0, 1])]
    names = propose_names(words, docs, labels, Xc, split)
    first = {c: v[0] for c, v in names.items()}
    assert len(set(first.values())) == 2
    assert all(n.startswith("Kubernetes") for n in first.values())
    assert any(":" in n for n in first.values())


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
