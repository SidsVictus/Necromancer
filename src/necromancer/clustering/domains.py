"""Build, store and report the dynamic domains.

``build_domains`` clusters every embedded repo (topic does not depend on the
verdict), names the clusters, matches them to the domains of the previous
build so ids, slugs and names survive a rebuild, and stores the result.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

import numpy as np
from loguru import logger
from sqlalchemy import select, text

from necromancer.clustering import cluster as C
from necromancer.clustering import naming as N
from necromancer.db.models import ELIGIBLE_STATUSES, Domain, Repo
from necromancer.embeddings import store
from necromancer.embeddings.text import keyword_document

#: A new cluster takes over an old domain's identity at or above this match score.
MATCH_THRESHOLD = 0.5
#: A cluster is "grouped by writing system" when this share of members is in one.
SCRIPT_SHARE = 0.6
#: README characters read for the keyword documents (the opening is what matters).
README_CHARS = 8000

_ELIGIBLE = {s.value for s in ELIGIBLE_STATUSES}


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _status(value) -> str:
    return value.value if hasattr(value, "value") else str(value or "")


@dataclass
class Corpus:
    repo_ids: list[int]
    full_names: list[str]
    statuses: list[str]
    old_domain: list[int | None]
    docs: list[str]
    scripts: list[str | None]
    X: np.ndarray


@dataclass
class DomainInfo:
    label: int
    members: list[int]            # indexes into the corpus
    name: str = ""
    slug: str = ""
    blurb: str = ""
    keywords: list[str] = field(default_factory=list)
    name_source: str = "auto"
    domain_id: int | None = None  # existing id when matched
    matched_score: float = 0.0
    old_name: str | None = None
    repo_count: int = 0
    eligible_count: int = 0
    coherence: float = 0.0
    samples: list[str] = field(default_factory=list)


@dataclass
class BuildReport:
    total_repos: int
    embedded: int
    metrics: dict
    params: str
    sweep: list[dict]
    domains: list[DomainInfo]
    kept: int = 0
    created: int = 0
    retired: list[str] = field(default_factory=list)
    dry_run: bool = False


def _session_factory(session_factory):
    if session_factory is None:
        from necromancer.db.session import get_session

        return get_session
    return session_factory


def load_corpus(session_factory=None, collection=None, with_docs: bool = True) -> Corpus:
    """Every repo that has a vector, with its vector and keyword document."""
    session_factory = _session_factory(session_factory)
    collection = collection if collection is not None else store.get_collection()
    with session_factory() as session:
        cols = [Repo.id, Repo.github_id, Repo.full_name, Repo.status, Repo.domain_id, Repo.embedding_id]
        if with_docs:
            cols += [Repo.description, Repo.topics, Repo.summary, Repo.readme]
        rows = session.execute(select(*cols).where(Repo.embedding_id.is_not(None)).order_by(Repo.id)).all()
    by_key = {r.embedding_id: r for r in rows}
    keys, X = store.fetch_vectors(collection, list(by_key))
    picked = [by_key[k] for k in keys]
    docs, scripts = [], []
    if with_docs:
        for r in picked:
            readme = (r.readme or "")[:README_CHARS]
            fields = {"description": r.description, "topics": r.topics, "summary": r.summary, "readme": readme}
            docs.append(keyword_document(fields))
            scripts.append(N.script_of((r.description or "") + "\n" + readme))
    missing = len(rows) - len(picked)
    if missing:
        logger.warning(f"{missing} rows have an embedding_id but no vector; run `necromancer embed`")
    return Corpus(
        repo_ids=[r.id for r in picked],
        full_names=[r.full_name for r in picked],
        statuses=[_status(r.status) for r in picked],
        old_domain=[r.domain_id for r in picked],
        docs=docs,
        scripts=scripts,
        X=X,
    )


def merge_script_clusters(labels: np.ndarray, scripts: list[str | None]) -> tuple[np.ndarray, dict[int, str]]:
    """Clusters made mostly of repos in one non-Latin writing system are
    grouped by script, not topic: join those that share a script into one."""
    labels = labels.copy()
    first_of: dict[str, int] = {}
    script_of_label: dict[int, str] = {}
    arr = np.array([s or "" for s in scripts])
    for c in sorted(int(x) for x in np.unique(labels) if x >= 0):
        members = arr[labels == c]
        values, counts = np.unique(members, return_counts=True)
        best = int(np.argmax(counts))
        if values[best] and counts[best] / len(members) >= SCRIPT_SHARE:
            script = str(values[best])
            if script in first_of:
                labels[labels == c] = first_of[script]
            else:
                first_of[script] = c
                script_of_label[c] = script
    return labels, script_of_label


def _central_members(Xc: np.ndarray, idx: np.ndarray, k: int) -> list[int]:
    cent = C.normalize(Xc[idx].mean(axis=0, keepdims=True))[0]
    order = np.argsort(-(Xc[idx] @ cent))
    return [int(idx[i]) for i in order[:k]]


def _old_domains(session) -> dict[int, Domain]:
    return {d.id: d for d in session.query(Domain).all()}


def match_previous(
    new_members: dict[int, np.ndarray], old_members: dict[int, np.ndarray], Xc: np.ndarray
) -> dict[int, tuple[int, float]]:
    """{new label: (old domain id, score)} one to one. The score averages the
    share of the old domain's repos that landed in the new cluster and the
    cosine similarity of the two centres, so a domain keeps its identity
    when the corpus grows around it."""
    from scipy.optimize import linear_sum_assignment

    new_keys = list(new_members)
    old_keys = [k for k, v in old_members.items() if len(v)]
    if not new_keys or not old_keys:
        return {}
    new_c = np.vstack([C.normalize(Xc[new_members[k]].mean(axis=0, keepdims=True))[0] for k in new_keys])
    old_c = np.vstack([C.normalize(Xc[old_members[k]].mean(axis=0, keepdims=True))[0] for k in old_keys])
    cos = new_c @ old_c.T
    score = np.zeros_like(cos)
    for j, ok in enumerate(old_keys):
        old_set = set(old_members[ok].tolist())
        for i, nk in enumerate(new_keys):
            inter = len(old_set.intersection(new_members[nk].tolist()))
            score[i, j] = 0.5 * (inter / len(old_set)) + 0.5 * max(cos[i, j], 0.0)
    rows, cols = linear_sum_assignment(-score)
    out = {}
    for i, j in zip(rows, cols):
        if score[i, j] >= MATCH_THRESHOLD:
            out[new_keys[i]] = (old_keys[j], float(score[i, j]))
    return out


def _name_still_fits(name: str, words: N.ClusterWords) -> bool:
    """An automatic name survives while its words are still among the cluster's top keywords."""
    if words.script:
        return name.lower().startswith(words.script.lower())
    top = words.terms[:15]
    parts = [p for p in name.lower().replace("-", " ").split() if p not in ("and", "projects")]
    return bool(parts) and all(any(N._overlaps(p, t) for t in top) for p in parts)


def build_domains(
    *,
    dry_run: bool = False,
    params: C.Params | None = None,
    session_factory: Callable | None = None,
    collection=None,
) -> BuildReport:
    session_factory = _session_factory(session_factory)
    collection = collection if collection is not None else store.get_collection()
    corpus = load_corpus(session_factory, collection)
    with session_factory() as session:
        total = session.query(Repo).count()
    n = len(corpus.repo_ids)
    if n < 10:
        logger.warning(f"Only {n} embedded repos; not enough to find domains")
        return BuildReport(total, n, {"n": n, "clusters": 0, "assigned_share": 0.0}, "-", [], [], dry_run=dry_run)

    result = C.cluster_vectors(corpus.X, params=params)
    Xc = result.space
    labels, script_labels = merge_script_clusters(result.labels, corpus.scripts)
    labels = C._relabel(labels)
    # Script labels follow the renumbering.
    script_by_new = {}
    for old_label, script in script_labels.items():
        idx = np.where(result.labels == old_label)[0]
        if len(idx):
            script_by_new[int(labels[idx[0]])] = script
    words = N.ctfidf(corpus.docs, labels)
    for c, s in script_by_new.items():
        if c in words:
            words[c].script = s

    infos: dict[int, DomainInfo] = {}
    for c in sorted(int(x) for x in np.unique(labels) if x >= 0):
        idx = np.where(labels == c)[0]
        w = words.get(c) or N.ClusterWords([], [], [])
        info = DomainInfo(label=c, members=idx.tolist())
        info.keywords = w.terms[:12]
        info.repo_count = len(idx)
        info.eligible_count = sum(1 for i in idx if corpus.statuses[i] in _ELIGIBLE)
        info.coherence = round(N.coherence(w), 3)
        info.samples = [corpus.full_names[i] for i in _central_members(Xc, idx, 10)]
        infos[c] = info

    # Identity: match to the previous build.
    with session_factory() as session:
        old = _old_domains(session)
        old_snapshot = {
            d.id: {"name": d.name, "slug": d.slug, "blurb": d.blurb, "name_source": d.name_source or "auto",
                   "cluster_id": d.cluster_id}
            for d in old.values()
        }
    old_members: dict[int, list[int]] = {}
    for i, d in enumerate(corpus.old_domain):
        if d is not None and d in old_snapshot:
            old_members.setdefault(d, []).append(i)
    matches = match_previous(
        {c: np.array(info.members) for c, info in infos.items()},
        {k: np.array(v) for k, v in old_members.items()},
        Xc,
    )

    taken_names: set[str] = set()
    taken_slugs: set[str] = set()
    # Matched domains first, so they keep what they had.
    for c, (old_id, score) in sorted(matches.items(), key=lambda kv: -kv[1][1]):
        info, prev, w = infos[c], old_snapshot[old_id], words.get(c) or N.ClusterWords([], [], [])
        info.domain_id, info.matched_score, info.old_name = old_id, round(score, 3), prev["name"]
        if prev["slug"]:
            keep_name = prev["name_source"] in ("llm", "manual") or _name_still_fits(prev["name"], w)
            if keep_name and prev["name"].lower() not in taken_names:
                info.name, info.name_source = prev["name"], prev["name_source"]
                info.blurb = prev["blurb"] if prev["name_source"] in ("llm", "manual") and prev["blurb"] else N.make_blurb(w)
                taken_names.add(info.name.lower())
            if prev["slug"] not in taken_slugs:
                info.slug = prev["slug"]
                taken_slugs.add(info.slug)
    for c in sorted(infos, key=lambda k: -infos[k].repo_count):
        info, w = infos[c], words.get(c) or N.ClusterWords([], [], [])
        if not info.name:
            info.name = N.make_name(w, taken_names)
            info.name_source = "auto"
            info.blurb = N.make_blurb(w)
        if not info.slug:
            info.slug = N.unique_slug(info.name, taken_slugs)

    metrics = dict(result.metrics)
    metrics["clusters"] = len(infos)
    metrics["assigned_share"] = round(float((labels >= 0).mean()), 4)
    metrics["silhouette"] = round(C.silhouette(Xc, labels), 4)
    retired = [old_snapshot[k]["name"] for k in old_snapshot if k not in {m[0] for m in matches.values()}]
    report = BuildReport(
        total_repos=total,
        embedded=n,
        metrics=metrics,
        params=result.params.label(),
        sweep=result.sweep,
        domains=sorted(infos.values(), key=lambda d: -d.repo_count),
        kept=len(matches),
        created=len(infos) - len(matches),
        retired=retired,
        dry_run=dry_run,
    )
    if not dry_run:
        store_domains(report, corpus, session_factory)
        from necromancer.embeddings.pipeline import sync_metadata

        sync_metadata(session_factory, collection)
    return report


def store_domains(report: BuildReport, corpus: Corpus, session_factory) -> None:
    """Write the domains and every repo's domain_id in one transaction.

    Domains that did not survive are deleted, and every reference to them
    (repos, daily_feed, shown_log) is cleared first, so nothing points at a
    missing row."""
    keep_ids = {d.domain_id for d in report.domains if d.domain_id is not None}
    now = _now()
    with session_factory() as session:
        old_ids = [d.id for d in session.query(Domain.id).all()]
        gone = [i for i in old_ids if i not in keep_ids]
        # Every repo starts with no domain; members are set below. Plain SQL, so
        # repos.updated_at is not touched: a new grouping is not a change to the repo.
        session.execute(text("UPDATE repos SET domain_id = NULL WHERE domain_id IS NOT NULL"))
        if gone:
            for table in ("daily_feed", "shown_log"):
                for start in range(0, len(gone), 500):
                    chunk = gone[start : start + 500]
                    marks = ",".join(str(int(i)) for i in chunk)
                    session.execute(text(f"UPDATE {table} SET domain_id = NULL WHERE domain_id IN ({marks})"))
            session.query(Domain).filter(Domain.id.in_(gone)).delete(synchronize_session=False)
        # cluster_id is unique: park the survivors on negative values before renumbering.
        for d in session.query(Domain).all():
            d.cluster_id = -d.id
        session.flush()
        for n, info in enumerate(report.domains):
            if info.domain_id is not None:
                dom = session.get(Domain, info.domain_id)
            else:
                dom = Domain(created_at=now)
                session.add(dom)
            dom.cluster_id = n
            dom.name = info.name[:100]
            dom.slug = info.slug
            dom.blurb = info.blurb
            dom.description = info.blurb
            dom.keywords = json.dumps(info.keywords)
            dom.name_source = info.name_source
            dom.repo_count = info.repo_count
            dom.eligible_count = info.eligible_count
            dom.updated_at = now
            session.flush()
            info.domain_id = dom.id
            _set_domain(session, [corpus.repo_ids[i] for i in info.members], dom.id)
    logger.info(f"Stored {len(report.domains)} domains ({report.kept} kept, {report.created} new, {len(report.retired)} retired)")


def _set_domain(session, repo_ids: list[int], domain_id: int) -> None:
    for start in range(0, len(repo_ids), 900):
        marks = ",".join(str(int(i)) for i in repo_ids[start : start + 900])
        session.execute(text(f"UPDATE repos SET domain_id = :d WHERE id IN ({marks})"), {"d": int(domain_id)})


def assign_unplaced(session_factory=None, collection=None) -> tuple[int, int]:
    """Give repos with a vector but no domain (new arrivals) to the nearest
    domain, by the same rule the build uses for leftovers. No reclustering.
    Returns (placed, still unplaced)."""
    session_factory = _session_factory(session_factory)
    collection = collection if collection is not None else store.get_collection()
    corpus = load_corpus(session_factory, collection, with_docs=False)
    if not corpus.repo_ids:
        return 0, 0
    Xc = C.centre(corpus.X)
    labels = np.array([d if d is not None else -1 for d in corpus.old_domain], dtype=int)
    if (labels >= 0).sum() == 0:
        return 0, int((labels < 0).sum())
    new = C.assign_noise(Xc, labels)
    placed = np.where((labels < 0) & (new >= 0))[0]
    with session_factory() as session:
        for dom_id in np.unique(new[placed]):
            _set_domain(session, [corpus.repo_ids[i] for i in placed if new[i] == dom_id], int(dom_id))
        refresh_counts(session)
    if len(placed):
        from necromancer.embeddings.pipeline import sync_metadata

        sync_metadata(session_factory, collection)
    return len(placed), int((new < 0).sum())


def refresh_counts(session) -> None:
    """repo_count and eligible_count from the current assignments."""
    eligible = [s.value for s in ELIGIBLE_STATUSES]
    for dom in session.query(Domain).all():
        dom.repo_count = session.query(Repo).filter(Repo.domain_id == dom.id).count()
        dom.eligible_count = session.query(Repo).filter(Repo.domain_id == dom.id, Repo.status.in_(eligible)).count()


def rename_domain(slug: str, name: str, blurb: str | None = None, source: str = "manual", session_factory=None) -> bool:
    """The hook for a person or an LLM to rename a domain. The name survives
    rebuilds while the cluster is recognisably the same."""
    if source not in ("manual", "llm"):
        raise ValueError("source must be 'manual' or 'llm'")
    session_factory = _session_factory(session_factory)
    with session_factory() as session:
        dom = session.query(Domain).filter(Domain.slug == slug).first()
        if dom is None:
            return False
        dom.name = name[:100]
        if blurb:
            dom.blurb = blurb
            dom.description = blurb
        dom.name_source = source
        dom.updated_at = _now()
    return True


# --- Reporting -----------------------------------------------------------------

def evaluate_stored(session_factory=None, collection=None) -> dict:
    """Validity numbers for the domains as stored now."""
    session_factory = _session_factory(session_factory)
    corpus = load_corpus(session_factory, collection, with_docs=False)
    if not corpus.repo_ids:
        return {"embedded": 0}
    Xc = C.centre(corpus.X)
    ids = sorted({d for d in corpus.old_domain if d is not None})
    remap = {d: i for i, d in enumerate(ids)}
    labels = np.array([remap[d] if d is not None else -1 for d in corpus.old_domain], dtype=int)
    m = C.metrics(Xc, labels, C.max_cluster_size(len(labels), C.base_min_cluster_size(len(labels))))
    m["embedded"] = len(labels)
    cent = {}
    for d, i in remap.items():
        idx = np.where(labels == i)[0]
        cent[d] = [corpus.full_names[j] for j in _central_members(Xc, idx, 10)]
    m["samples"] = cent
    return m


def format_report(session_factory=None, collection=None, build: BuildReport | None = None) -> str:
    session_factory = _session_factory(session_factory)
    stats = evaluate_stored(session_factory, collection)
    with session_factory() as session:
        total = session.query(Repo).count()
        doms = session.query(Domain).order_by(Domain.repo_count.desc()).all()
        rows = [
            (d.id, d.name, d.slug, d.name_source, d.repo_count, d.eligible_count, json.loads(d.keywords or "[]"), d.blurb)
            for d in doms
        ]
    sizes = [r[4] for r in rows]
    lines = [
        "Necromancer domains report",
        f"Generated {_now():%Y-%m-%d %H:%M} UTC",
        "",
        f"Repos in database: {total}; with a vector: {stats.get('embedded', 0)}",
        f"Domains: {len(rows)}",
    ]
    if sizes:
        lines += [
            f"Size: smallest {min(sizes)}, median {int(np.median(sizes))}, largest {max(sizes)} "
            f"({stats.get('largest_share', 0):.1%} of embedded repos)",
            f"Repos with a domain: {sum(sizes)} of {stats.get('embedded', 0)} embedded "
            f"({stats.get('assigned_share', 0):.1%}); the rest are too far from every domain centre",
            f"Silhouette (cosine, centred vectors, sample of {C.SILHOUETTE_SAMPLE}): {stats.get('silhouette', 0):.3f} "
            "(-1..1; text embeddings of mixed software rarely pass 0.15)",
            f"Size spread: {N.entropy_bits(sizes):.2f} bits of entropy (max {np.log2(len(sizes)):.2f} if all equal)",
        ]
    if build is not None:
        lines += ["", f"Chosen parameters: {build.params}", "Sweep (best first):"]
        for row in sorted(build.sweep, key=lambda r: -r["score"]):
            lines.append(
                f"  {row['params']:44s} clusters={row['clusters']:3d} assigned={row['assigned_share']:.2f} "
                f"largest={row['largest_share']:.3f} silhouette={row['silhouette']:.3f} score={row['score']:.4f}"
            )
        lines.append(f"Identity: {build.kept} domains kept from the previous build, {build.created} new, "
                     f"{len(build.retired)} retired" + (f" ({', '.join(build.retired)})" if build.retired else ""))
    lines.append("")
    for (did, name, slug, source, count, eligible, keywords, blurb) in rows:
        lines.append(f"## {name}  [{slug}]  {count} repos, {eligible} eligible, name: {source}")
        lines.append(f"   {blurb}")
        lines.append(f"   keywords: {', '.join(keywords)}")
        for s in stats.get("samples", {}).get(did, []):
            lines.append(f"     - {s}")
        lines.append("")
    return "\n".join(lines)
