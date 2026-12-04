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
#: A cluster is "grouped by writing system" when this share of members is in
#: one; such a cluster is about a human language, not a topic, and is dissolved.
SCRIPT_SHARE = 0.6
#: A cluster whose best name describes fewer members than this has no clear
#: subject: it is split if big enough, otherwise dissolved.
CLARITY_MIN = 0.3
#: Two clusters that want the same name (or one name inside the other, "Agents"
#: and "AI Agents") merge when their centres are at least this close; below
#: it they are different parts of one family and get telling-apart names.
NAME_MERGE_SIM = 0.6
#: Rounds of (cluster the leftovers, clean up, place by neighbour vote). A
#: round that adds less than ROUND_MIN_GAIN of the corpus ends the loop.
ROUNDS = 2
ROUND_MIN_GAIN = 0.01
#: Domains smaller than this at the end are dissolved: too few repos to be a
#: useful filter, and where most leftover noise sits.
MIN_DOMAIN_SIZE = 10
#: Leftovers are scored in groups of this share of all leftovers, nearest first,
#: when measuring how far from a centre repos still belong.
THRESHOLD_GROUP = 0.04
#: Where the bar sits between the random rate (0) and the members' rate (1).
BELONG_BAR = 2 / 3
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
    refine_log: list[str] = field(default_factory=list)
    threshold_table: list[dict] = field(default_factory=list)
    threshold_refs: dict = field(default_factory=dict)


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


@dataclass
class Refinement:
    labels: np.ndarray
    words: dict[int, N.ClusterWords]
    log: list[str] = field(default_factory=list)


def clarity_needed(size: int) -> float:
    """Share of members the name must describe. A small cluster needs more:
    three repos sharing a word out of eight could be chance."""
    return max(CLARITY_MIN, 3.5 / max(size, 1))


def _name_key(name: str) -> frozenset[str]:
    return frozenset(N._stem(w.lower()) for w in name.replace("-", " ").split() if w.lower() != "and")


def _best_choice(w: N.ClusterWords | None) -> N.NameChoice | None:
    ch = N.name_choices(w) if w is not None else []
    return ch[0] if ch else None


def refine(Xc: np.ndarray, labels: np.ndarray, docs: list[str], scripts: list[str | None],
           min_size: int, rounds: int = 6) -> Refinement:
    """Make every cluster nameable and distinct.

    - A cluster mostly written in one non-Latin script is about a language,
      not a topic: dissolved.
    - A cluster whose best name covers few members has no clear subject:
      split in two or three if that yields clear parts, else dissolved.
    - Clusters that want the same name, or where one name sits inside the
      other, are the same thing to a reader: merged if their centres agree.
    Dissolved members are not lost; the nearest-domain step may place them."""
    labels = C._relabel(labels)
    log: list[str] = []
    script_arr = np.array([s or "" for s in scripts]) if scripts else np.array([""] * len(labels))
    tried_split: set[frozenset[int]] = set()
    words: dict[int, N.ClusterWords] = {}
    for _ in range(rounds):
        words = N.ctfidf(docs, labels)
        changed = False
        clusters = [int(c) for c in np.unique(labels) if c >= 0]
        next_id = max(clusters) + 1 if clusters else 0
        for c in clusters:
            idx = np.where(labels == c)[0]
            vals, counts = np.unique(script_arr[idx], return_counts=True)
            top = int(np.argmax(counts))
            if vals[top] and counts[top] / len(idx) >= SCRIPT_SHARE:
                labels[idx] = -1
                log.append(f"dissolved a {vals[top]}-language group of {len(idx)}")
                changed = True
                continue
            choice = _best_choice(words.get(c))
            if choice is not None and choice.coverage >= clarity_needed(len(idx)):
                continue
            label = choice.name if choice else "(no words)"
            key = frozenset(idx.tolist())
            parts_kept = 0
            if len(idx) >= 2 * min_size and key not in tried_split:
                tried_split.add(key)
                best_parts = None
                for k in (2, 3):
                    if len(idx) < k * min_size:
                        break
                    sub = C.kmeans_split(Xc, idx, k)
                    trial = labels.copy()
                    trial[idx] = -1
                    for part in range(k):
                        trial[idx[sub == part]] = next_id + part
                    tw = N.ctfidf(docs, trial)
                    clear = [part for part in range(k)
                             if (ch := _best_choice(tw.get(next_id + part)))
                             and ch.coverage >= clarity_needed(int((sub == part).sum()))
                             and (sub == part).sum() >= min_size]
                    if clear and (best_parts is None or len(clear) > len(best_parts[1])):
                        best_parts = (sub, clear, k)
                if best_parts is not None:
                    sub, clear, k = best_parts
                    labels[idx] = -1
                    for part in clear:
                        labels[idx[sub == part]] = next_id
                        next_id += 1
                    parts_kept = len(clear)
            if parts_kept:
                log.append(f"split vague '{label}' ({len(idx)} repos, clarity "
                           f"{choice.coverage if choice else 0:.2f}) into {parts_kept} clear part(s)")
            else:
                labels[idx] = -1
                log.append(f"dissolved vague '{label}' ({len(idx)} repos, clarity "
                           f"{choice.coverage if choice else 0:.2f})")
            changed = True
        if changed:
            labels = C._relabel(labels)
            continue
        # Same name, same thing.
        names = {c: ch.name for c in words if (ch := _best_choice(words[c]))}
        cents = C.centroids(Xc, labels)
        keys = [c for c in names if c in cents]
        pairs = []
        for a in range(len(keys)):
            for b in range(a + 1, len(keys)):
                ka, kb = _name_key(names[keys[a]]), _name_key(names[keys[b]])
                if ka and kb and (ka <= kb or kb <= ka):
                    sim = float(cents[keys[a]] @ cents[keys[b]])
                    if sim >= NAME_MERGE_SIM:
                        pairs.append((sim, keys[a], keys[b]))
        root = {c: c for c in keys}

        def find(c):
            while root[c] != c:
                c = root[c]
            return c

        for sim, a, b in sorted(pairs, reverse=True):
            ra, rb = find(a), find(b)
            if ra != rb:
                root[rb] = ra
                log.append(f"merged '{names[b]}' into '{names[a]}' (centre cosine {sim:.2f})")
                changed = True
        if not changed:
            break
        for c in keys:
            r = find(c)
            if r != c:
                labels[labels == c] = r
        labels = C._relabel(labels)
    words = N.ctfidf(docs, labels)
    return Refinement(labels, words, log)


def _token_sets(docs: list[str]) -> list[set[str]]:
    out = []
    for d in docs:
        toks = set(N.analyze(d))
        out.append(toks | {N._stem(t) for t in toks if " " not in t})
    return out


def _hits(tokens: set[str], terms: list[str]) -> bool:
    return any(t in tokens or (" " not in t and N._stem(t) in tokens) for t in terms)


def measure_threshold(Xc: np.ndarray, labels: np.ndarray, docs: list[str], words: dict[int, N.ClusterWords],
                      seed: int = 0) -> tuple[float, list[dict], dict]:
    """Choose how close to a domain's centre a leftover repo must be to join it.

    Each leftover is offered the domain most of its nearest placed neighbours
    are in, with a confidence (see ``cluster.neighbour_vote``). Evidence of
    belonging: the repo uses at least one of that domain's top ten keywords.
    Members of the domains do this at a high rate; a repo set against a random
    other domain does it at a low rate. Leftovers are ranked by confidence and
    scored in groups, most confident first; the threshold is where a group's
    rate first falls below the bar, two thirds of the way from the random rate
    to the members' rate. Returns (threshold, the table, the reference rates)."""
    tokens = _token_sets(docs)
    terms = {c: w.terms[:10] for c, w in words.items()}
    best, s1 = C.neighbour_vote(Xc, labels)
    members = np.where(labels >= 0)[0]
    left = np.where(labels < 0)[0]
    if not len(members) or not len(left) or len(terms) < 2:
        return 1.0, [], {}
    member_rate = float(np.mean([_hits(tokens[i], terms.get(int(labels[i]), [])) for i in members]))
    rng = np.random.default_rng(seed)
    keys = list(terms)
    rand = []
    for i in left:
        other = keys[int(rng.integers(len(keys)))]
        if other == best[i]:
            other = keys[(keys.index(other) + 1) % len(keys)]
        rand.append(_hits(tokens[i], terms[other]))
    random_rate = float(np.mean(rand))
    bar = random_rate + BELONG_BAR * (member_rate - random_rate)
    order = left[np.argsort(-s1[left])]
    size = max(25, int(len(left) * THRESHOLD_GROUP))
    table, threshold = [], 1.0
    open_ = True
    for start in range(0, len(order), size):
        grp = order[start : start + size]
        rate = float(np.mean([_hits(tokens[i], terms.get(int(best[i]), [])) for i in grp]))
        row = {"from": float(s1[grp].max()), "to": float(s1[grp].min()), "n": len(grp), "rate": rate,
               "taken": open_ and rate >= bar}
        if row["taken"]:
            threshold = row["to"]
        else:
            open_ = False
        table.append(row)
    refs = {"member_rate": member_rate, "random_rate": random_rate, "bar": bar}
    return float(threshold), table, refs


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


def propose_names(words: dict[int, N.ClusterWords], docs: list[str], labels: np.ndarray,
                  Xc: np.ndarray | None = None,
                  split_families: list[tuple[str, list[int]]] | None = None) -> dict[int, list[str]]:
    """Candidate names per cluster, best first.

    Clusters whose best names clash (the same words) and whose centres are
    related form a family. The largest keeps the plain name; each sibling is
    called "<name>: <what sets it apart>" when a word clearly does
    ("Kubernetes: Scheduling"), else it falls back to its own next name that
    does not clash. Names where one sits inside the other ("Kubernetes",
    "Kubernetes Operators") already say different things and are left alone."""
    cands = {c: N.name_candidates(w) for c, w in words.items()}
    # Parts of a domain that was split for size all carry its name plus what
    # sets each apart ("AI Agents: Terminal"), so a reader sees one family.
    in_split: set[int] = set()
    for head, kids in split_families or []:
        kids = [k for k in kids if k in cands]
        subs = N.sibling_terms(docs, labels, kids, head, min_support=0.2)
        used: set[str] = set()
        for k in sorted(kids, key=lambda k: -int((labels == k).sum())):
            pick = next((t for t in subs.get(k, []) if t not in used), None)
            if pick is not None:
                used.add(pick)
                cands[k] = [f"{head}: {N.display_name(pick)}"] + cands[k]
            in_split.add(k)
    best = {c: v[0] for c, v in cands.items() if v and c not in in_split}
    keys = {c: _name_key(n) for c, n in best.items()}
    cents = C.centroids(Xc, labels) if Xc is not None else {}
    size = {c: int((labels == c).sum()) for c in best}
    families: list[list[int]] = []
    for c in sorted(best, key=lambda k: -size[k]):
        for fam in families:
            k0 = keys[fam[0]]
            # Unrelated clusters wanting the same word are not one family; the
            # unique-name step later gives the smaller one its next candidate.
            related = not cents or float(cents[c] @ cents[fam[0]]) >= 0.3
            if keys[c] and related and keys[c] == k0:
                fam.append(c)
                break
        else:
            families.append([c])
    for fam in families:
        if len(fam) < 2:
            continue
        head = best[fam[0]]
        subs = N.sibling_terms(docs, labels, fam, head)
        used: set[str] = set()
        for c in fam[1:]:
            pick = next((t for t in subs.get(c, []) if t not in used), None)
            own = [n for n in cands[c] if _name_key(n) != keys[fam[0]]]
            if pick is not None and size[c] >= MIN_DOMAIN_SIZE:
                used.add(pick)
                cands[c] = [f"{head}: {N.display_name(pick)}"] + own + cands[c]
            else:
                cands[c] = own + cands[c]
    return cands


def _name_still_fits(name: str, candidates: list[str]) -> bool:
    """An automatic name survives a rebuild while it is still one of the
    cluster's two best names, so a shift in members (or better naming rules)
    can rename it, but small wobbles do not."""
    return name.lower() in [c.lower() for c in candidates[:2]]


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
    small = C.second_min_cluster_size(n)
    # Clusters from the first pass (cores only), then smaller topics among the leftovers.
    first = C._relabel(result.core_labels)
    labels = first
    rounds: list[dict] = []
    log: list[str] = []
    table, refs, threshold = [], {}, 1.0
    for r in range(ROUNDS):
        staged = C.second_pass(Xc, labels, result.params, small)
        refined = refine(Xc, staged, corpus.docs, corpus.scripts, small)
        log += [f"round {r + 1}: {e}" for e in refined.log]
        t, tab, rf = measure_threshold(Xc, refined.labels, corpus.docs, refined.words)
        best, confidence = C.neighbour_vote(Xc, refined.labels)
        voted = np.where((refined.labels < 0) & (confidence >= t), best, refined.labels)
        rounds.append({"staged": float((staged >= 0).mean()), "refined": float((refined.labels >= 0).mean()),
                       "threshold": float(t), "voted": float((voted >= 0).mean())})
        if r == 0 or tab:
            table, refs, threshold = tab, rf, t
        gain = float((voted >= 0).mean() - (labels >= 0).mean())
        labels = C._relabel(voted)
        if gain < ROUND_MIN_GAIN:
            break
    # A domain too big to browse is split (placement can grow a broad topic past the cap).
    max_size = C.max_cluster_size(n, C.base_min_cluster_size(n))
    split_families: list[tuple[str, list[int]]] = []
    if (np.bincount(labels[labels >= 0]) > max_size).any():
        parent_words = N.ctfidf(corpus.docs, labels)
        parent_labels = labels
        labels = C._relabel(C.split_large(Xc, labels, max_size, result.params))
        for p_label in np.unique(parent_labels[parent_labels >= 0]):
            kids = [int(k) for k in np.unique(labels[parent_labels == p_label]) if k >= 0]
            if len(kids) > 1:
                head = (N.name_candidates(parent_words.get(int(p_label))) or ["Projects"])[0]
                split_families.append((head, kids))
                log.append(f"split '{head}' ({int((parent_labels == p_label).sum())} repos, over the cap of "
                           f"{max_size}) into {len(kids)} parts")
    sizes = np.bincount(labels[labels >= 0]) if (labels >= 0).any() else np.array([])
    tiny = [c for c, k in enumerate(sizes) if 0 < k < MIN_DOMAIN_SIZE]
    if tiny:
        labels = np.where(np.isin(labels, tiny), -1, labels)  # no renumbering: split families keep their labels
        log.append(f"dissolved {len(tiny)} domains under {MIN_DOMAIN_SIZE} repos")
    words = N.ctfidf(corpus.docs, labels)
    if tiny:
        # Labels moved: keep split families pointing at live clusters only.
        split_families = [(h, [k for k in kids if (labels == k).any()]) for h, kids in split_families]
    proposals = propose_names(words, corpus.docs, labels, Xc, split_families)

    infos: dict[int, DomainInfo] = {}
    for c in sorted(int(x) for x in np.unique(labels) if x >= 0):
        idx = np.where(labels == c)[0]
        w = words.get(c) or N.ClusterWords([], [], [])
        info = DomainInfo(label=c, members=idx.tolist())
        info.keywords = [t for t in w.terms if N._nameable(t)][:12] or w.terms[:12]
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
            keep_name = prev["name_source"] in ("llm", "manual") or _name_still_fits(prev["name"], proposals.get(c, []))
            if keep_name and prev["name"].lower() not in taken_names:
                info.name, info.name_source = prev["name"], prev["name_source"]
                info.blurb = prev["blurb"] if prev["name_source"] in ("llm", "manual") and prev["blurb"] else N.make_blurb(w)
                taken_names.add(info.name.lower())
            # The slug is the domain's address: it stays unless an automatic
            # name changed, in which case it follows the new name.
            if info.name and prev["slug"] not in taken_slugs:
                info.slug = prev["slug"]
                taken_slugs.add(info.slug)
    for c in sorted(infos, key=lambda k: -infos[k].repo_count):
        info, w = infos[c], words.get(c) or N.ClusterWords([], [], [])
        if not info.name:
            info.name = N.first_free(proposals.get(c, []), taken_names)
            info.name_source = "auto"
            info.blurb = N.make_blurb(w)
        if not info.slug:
            info.slug = N.unique_slug(info.name, taken_slugs)

    metrics = dict(result.metrics)
    metrics["clusters"] = len(infos)
    metrics["first_pass_share"] = round(float((first >= 0).mean()), 4)
    metrics["rounds"] = rounds
    metrics["threshold"] = round(threshold, 4)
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
        refine_log=log,
        threshold_table=table,
        threshold_refs=refs,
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
        m = build.metrics
        if "first_pass_share" in m:
            lines += ["", "Coverage, step by step:", f"  first pass (cluster cores):           {m['first_pass_share']:.1%}"]
            for i, rd in enumerate(m.get("rounds", []), 1):
                lines += [
                    f"  round {i}: plus clusters among leftovers: {rd['staged']:.1%}",
                    f"           after dissolving vague groups:  {rd['refined']:.1%}",
                    f"           plus neighbour vote (>= {rd['threshold']:.3f}): {rd['voted']:.1%}",
                ]
        if build.refine_log:
            lines += ["", "Clean-up decisions:"] + [f"  - {entry}" for entry in build.refine_log]
        if build.threshold_table:
            r = build.threshold_refs
            lines += [
                "",
                "Choosing the nearest-domain threshold. A leftover 'belongs' when it uses one of the",
                f"domain's top ten keywords. Members do: {r['member_rate']:.0%}. Against a random domain: "
                f"{r['random_rate']:.0%}. Bar: {r['bar']:.0%}.",
                "  vote confidence             repos   use its keywords",
            ]
            for row in build.threshold_table:
                mark = "taken" if row["taken"] else ""
                lines.append(f"  {row['from']:.3f} .. {row['to']:.3f}        {row['n']:5d}   {row['rate']:5.0%}   {mark}")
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
