"""Find topical groups in repo embeddings, with no fixed list and no per-corpus tuning.

Steps, and why:
1. Centre and re-normalise the vectors. Every README embedding shares a
   large "this is a software project" component (the mean vector has norm
   ~0.43); removing it lets topic differences dominate.
2. PCA to 50 dimensions, then smooth: replace each point by the mean of its
   nearest neighbours, twice. HDBSCAN on raw sentence embeddings finds a few
   dense cores and calls 70-90% of repos noise, because the space is a
   continuum. Smoothing pulls each neighbourhood together (a cheap stand-in
   for UMAP, which is not installed) and scales to large corpora.
3. PCA down to a few dimensions and HDBSCAN, with ``min_cluster_size``
   derived from the corpus size. A small sweep around it picks the setting
   with the best ``objective``; on large corpora the sweep runs on a sample.
4. Split clusters that are too large; merge clusters whose centres are near
   duplicates.
5. Give leftover ("noise") repos to the nearest cluster when they are at
   least as close to its centre as most of its own members are.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from loguru import logger

#: The sweep runs on at most this many vectors; the final fit uses them all.
SWEEP_SAMPLE = 20000
#: Silhouette is quadratic in size, so it is measured on a sample.
SILHOUETTE_SAMPLE = 4000
#: Centres closer than this (cosine, centred space) are the same topic twice.
MERGE_SIMILARITY = 0.75
#: A leftover repo joins a cluster if it is at least as close to the centre as
#: the closest (100 - this)% of the cluster's own members.
NOISE_PERCENTILE = 5.0
#: Dimensions kept before smoothing.
PRE_DIMS = 50
SMOOTH_ITERATIONS = 2


@dataclass(frozen=True)
class Params:
    dims: int
    min_cluster_size: int
    min_samples: int
    selection: str = "leaf"   # HDBSCAN cluster_selection_method
    smooth_k: int = 10        # neighbours averaged in the smoothing step

    def label(self) -> str:
        return (
            f"dims={self.dims} mcs={self.min_cluster_size} ms={self.min_samples} "
            f"sel={self.selection} k={self.smooth_k}"
        )

    def scaled(self, factor: float) -> "Params":
        """The same setting for a sample of the corpus."""
        return Params(
            self.dims,
            max(5, int(round(self.min_cluster_size * factor))),
            max(2, int(round(self.min_samples * factor))),
            self.selection,
            self.smooth_k,
        )


@dataclass
class Result:
    labels: np.ndarray                # final labels, -1 = no domain
    core_labels: np.ndarray           # labels before leftovers were assigned
    params: Params
    metrics: dict
    sweep: list[dict] = field(default_factory=list)
    space: np.ndarray | None = None   # the centred unit vectors the labels refer to


def normalize(X: np.ndarray) -> np.ndarray:
    X = np.asarray(X, dtype=np.float32)
    n = np.linalg.norm(X, axis=1, keepdims=True)
    n[n == 0] = 1.0
    return X / n


def centre(X: np.ndarray, mean: np.ndarray | None = None) -> np.ndarray:
    X = normalize(X)
    mean = X.mean(axis=0) if mean is None else mean
    return normalize(X - mean)


def base_min_cluster_size(n: int) -> int:
    """About sqrt(n)/5: 5 for a few hundred repos, ~14 at 5,000, ~90 at
    200,000. Domains then number in the tens to low hundreds."""
    return max(5, int(round(math.sqrt(max(n, 1)) / 5)))


def max_share(n: int) -> float:
    """The largest share of the corpus one domain should hold: 4/sqrt(n),
    so about 23% at 300 repos (a small corpus has few topics), 6% at 5,000
    and 3% from about 18,000 repos up."""
    return min(0.5, max(0.03, 4 / math.sqrt(max(n, 1))))


def max_cluster_size(n: int, mcs: int) -> int:
    return max(int(max_share(n) * n), 4 * mcs)


def _pca(X: np.ndarray, dims: int, seed: int = 0) -> np.ndarray:
    from sklearn.decomposition import PCA

    dims = max(2, min(dims, X.shape[1], X.shape[0] - 1))
    return normalize(PCA(n_components=dims, random_state=seed).fit_transform(X))


def smooth(P: np.ndarray, k: int, iterations: int = SMOOTH_ITERATIONS) -> np.ndarray:
    """Average each point with its k nearest neighbours (found once)."""
    from sklearn.neighbors import NearestNeighbors

    k = max(2, min(k, len(P) - 1))
    _, ind = NearestNeighbors(n_neighbors=k).fit(P).kneighbors(P)
    S = P
    for _ in range(iterations):
        S = normalize(S[ind].mean(axis=1))
    return S


def reduce(Xc: np.ndarray, dims: int, smooth_k: int, seed: int = 0) -> np.ndarray:
    """Centred unit vectors -> the low-dimensional space HDBSCAN runs in."""
    P = _pca(Xc, PRE_DIMS, seed)
    if smooth_k > 1:
        P = smooth(P, smooth_k)
    return _pca(P, dims, seed)


def run_hdbscan(Z: np.ndarray, mcs: int, ms: int, selection: str = "leaf") -> np.ndarray:
    from hdbscan import HDBSCAN

    if len(Z) < max(mcs * 2, 4):
        return np.full(len(Z), -1, dtype=int)
    clusterer = HDBSCAN(
        min_cluster_size=mcs,
        min_samples=ms,
        metric="euclidean",
        cluster_selection_method=selection,
    )
    return clusterer.fit_predict(Z.astype(np.float64)).astype(int)


def centroids(X: np.ndarray, labels: np.ndarray) -> dict[int, np.ndarray]:
    return {int(c): normalize(X[labels == c].mean(axis=0, keepdims=True))[0] for c in np.unique(labels) if c >= 0}


def _relabel(labels: np.ndarray) -> np.ndarray:
    """Number clusters 0..k-1, biggest first; keep -1."""
    out = np.full_like(labels, -1)
    ids, counts = np.unique(labels[labels >= 0], return_counts=True)
    for new, old in enumerate(ids[np.argsort(-counts, kind="stable")]):
        out[labels == old] = new
    return out


def split_large(X: np.ndarray, labels: np.ndarray, max_size: int, p: Params) -> np.ndarray:
    """Break up clusters larger than ``max_size``: first by HDBSCAN on the
    members alone, and if that finds no structure, by k-means."""
    from sklearn.cluster import KMeans

    labels = labels.copy()
    next_id = int(labels.max()) + 1 if labels.size else 0
    queue = [int(c) for c in np.unique(labels) if c >= 0]
    rounds = 0
    while queue and rounds < 500:
        rounds += 1
        c = queue.pop()
        idx = np.where(labels == c)[0]
        if len(idx) <= max_size:
            continue
        sub_X = X[idx]
        sub_mcs = max(5, min(p.min_cluster_size, len(idx) // 4))
        sub = run_hdbscan(reduce(centre(sub_X), p.dims, p.smooth_k), sub_mcs, max(2, sub_mcs // 3), p.selection)
        found = [s for s in np.unique(sub) if s >= 0]
        if len(found) >= 2 and (sub >= 0).mean() >= 0.3:
            # Members HDBSCAN left out go to the nearest new part.
            cents = centroids(sub_X, sub)
            keys = list(cents)
            M = np.vstack([cents[k] for k in keys])
            for i in np.where(sub < 0)[0]:
                sub[i] = keys[int(np.argmax(M @ sub_X[i]))]
        elif len(idx) > 2 * max_size:
            # No structure inside, but far too big to browse: cut it evenly.
            k = max(2, math.ceil(len(idx) / max_size))
            sub = KMeans(n_clusters=k, n_init=4, random_state=0).fit_predict(sub_X)
        else:
            continue  # a big cluster with no inner structure stays whole
        parts = [s for s in np.unique(sub) if s >= 0]
        if len(parts) < 2:
            continue
        for n_part, s in enumerate(parts):
            members = idx[sub == s]
            if n_part == 0:
                labels[members] = c
            else:
                labels[members] = next_id
                c_new = next_id
                next_id += 1
                queue.append(c_new)
        queue.append(c)
    return labels


def merge_close(X: np.ndarray, labels: np.ndarray, max_size: int, threshold: float = MERGE_SIMILARITY) -> np.ndarray:
    """Join clusters whose centres are near duplicates, closest pair first,
    as long as the result is not oversized."""
    labels = labels.copy()
    while True:
        cents = centroids(X, labels)
        keys = list(cents)
        if len(keys) < 2:
            return labels
        M = np.vstack([cents[k] for k in keys])
        S = M @ M.T
        np.fill_diagonal(S, -1.0)
        sizes = {k: int((labels == k).sum()) for k in keys}
        merged = False
        for flat in np.argsort(-S, axis=None):
            a, b = divmod(int(flat), len(keys))
            if S[a, b] < threshold:
                break
            if a >= b or sizes[keys[a]] + sizes[keys[b]] > max_size:
                continue
            labels[labels == keys[b]] = keys[a]
            merged = True
            break
        if not merged:
            return labels


def assign_noise(X: np.ndarray, labels: np.ndarray, percentile: float = NOISE_PERCENTILE) -> np.ndarray:
    """Leftovers join the nearest cluster when they are at least as close to its
    centre as the closest ``100 - percentile``% of its own members. The bar is
    set by each cluster's own spread, so it adapts to tight and loose topics."""
    labels = labels.copy()
    cents = centroids(X, labels)
    if not cents:
        return labels
    keys = list(cents)
    M = np.vstack([cents[k] for k in keys])
    bar = {k: float(np.percentile(X[labels == k] @ cents[k], percentile)) for k in keys}
    noise = np.where(labels < 0)[0]
    if len(noise) == 0:
        return labels
    S = X[noise] @ M.T
    best = np.argmax(S, axis=1)
    for row, i in enumerate(noise):
        k = keys[int(best[row])]
        if S[row, best[row]] >= bar[k]:
            labels[i] = k
    return labels


def silhouette(X: np.ndarray, labels: np.ndarray, seed: int = 0) -> float:
    from sklearn.metrics import silhouette_score

    idx = np.where(labels >= 0)[0]
    if len(idx) < 10 or len(np.unique(labels[idx])) < 2:
        return 0.0
    if len(idx) > SILHOUETTE_SAMPLE:
        idx = np.random.default_rng(seed).choice(idx, SILHOUETTE_SAMPLE, replace=False)
    if len(np.unique(labels[idx])) < 2:
        return 0.0
    return float(silhouette_score(X[idx], labels[idx], metric="cosine"))


def metrics(X: np.ndarray, labels: np.ndarray, max_size: int) -> dict:
    n = len(labels)
    assigned = labels >= 0
    sizes = np.bincount(labels[assigned]) if assigned.any() else np.array([0])
    sizes = sizes[sizes > 0]
    return {
        "n": n,
        "clusters": int(len(sizes)),
        "assigned_share": round(float(assigned.mean()), 4) if n else 0.0,
        "largest_share": round(float(sizes.max() / n), 4) if n and len(sizes) else 0.0,
        "median_size": float(np.median(sizes)) if len(sizes) else 0.0,
        "silhouette": round(silhouette(X, labels), 4),
        "oversized": int((sizes > max_size).sum()),
    }


def objective(m: dict) -> float:
    """Higher is better: silhouette (measured in the centred 384-dimension
    space, not the reduced one, so the reduction cannot flatter itself) times
    the square root of the share of repos given a domain, minus a penalty
    for any cluster above ``max_share`` of the corpus.

    Silhouette alone favours a few tight clusters that leave most repos
    homeless; coverage alone favours one blob. The product wants both."""
    if m["clusters"] < 2:
        return -1.0
    sil = max(m["silhouette"], 0.0)
    penalty = max(0.0, m["largest_share"] - max_share(m["n"])) * 2
    return sil * math.sqrt(m["assigned_share"]) - penalty


def candidates(n: int) -> list[Params]:
    """A small grid around the size-derived defaults."""
    base = base_min_cluster_size(n)
    out: list[Params] = []
    for f in (0.75, 1.0, 1.5, 2.0):
        mcs = max(5, int(round(base * f)))
        for ms in sorted({max(2, mcs // 4), max(2, mcs // 2)}):
            for dims in (8, 16):
                out.append(Params(dims, mcs, ms, "leaf", 10))
    return list(dict.fromkeys(out))


def fit(Xc: np.ndarray, p: Params) -> tuple[np.ndarray, np.ndarray]:
    """One full pass with fixed parameters on centred unit vectors.
    Returns (labels before leftovers were assigned, final labels)."""
    max_size = max_cluster_size(len(Xc), p.min_cluster_size)
    core = run_hdbscan(reduce(Xc, p.dims, p.smooth_k), p.min_cluster_size, p.min_samples, p.selection)
    core = split_large(Xc, core, max_size, p)
    core = merge_close(Xc, core, max_size)
    final = assign_noise(Xc, core)
    # Renumber both the same way (biggest final cluster first).
    renum = _relabel(final)
    mapping = {int(o): int(r) for o, r in zip(final, renum) if o >= 0}
    core_renum = np.array([mapping.get(int(c), -1) if c >= 0 else -1 for c in core], dtype=int)
    return core_renum, renum


def cluster_vectors(X: np.ndarray, params: Params | None = None, seed: int = 0) -> Result:
    """Cluster embedding vectors. With ``params`` None a sweep chooses them."""
    Xc = centre(X)
    n = len(Xc)
    if n < 10:
        empty = np.full(n, -1, dtype=int)
        return Result(empty, empty, params or Params(8, 5, 2), {"n": n, "clusters": 0, "assigned_share": 0.0}, space=Xc)

    sweep_rows: list[dict] = []
    if params is None:
        S = Xc
        if n > SWEEP_SAMPLE:
            S = Xc[np.random.default_rng(seed).choice(n, SWEEP_SAMPLE, replace=False)]
        scale = len(S) / n
        best, best_score = None, -math.inf
        for p in candidates(n):
            ps = p.scaled(scale)
            _core, final = fit(S, ps)
            m = metrics(S, final, max_cluster_size(len(S), ps.min_cluster_size))
            score = objective(m)
            sweep_rows.append({"params": p.label(), **m, "score": round(score, 4)})
            logger.debug(f"sweep {p.label()}: {m} score={score:.4f}")
            if score > best_score:
                best, best_score = p, score
        params = best

    core, final = fit(Xc, params)
    m = metrics(Xc, final, max_cluster_size(n, params.min_cluster_size))
    m["core_assigned_share"] = round(float((core >= 0).mean()), 4)
    m["score"] = round(objective(m), 4)
    logger.info(f"Clustered {n} repos with {params.label()}: {m}")
    return Result(final, core, params, m, sweep_rows, space=Xc)


def second_min_cluster_size(n: int) -> int:
    """The second pass looks for smaller topics among the leftovers: half the
    first pass's minimum size, never below 5."""
    return max(5, base_min_cluster_size(n) // 2)


def second_pass(Xc: np.ndarray, labels: np.ndarray, p: Params, mcs: int) -> np.ndarray:
    """Cluster the repos the first pass left out, on their own, with a smaller
    minimum size. A small topic drowned by big neighbours in the first pass
    stands out once those neighbours are gone. New clusters get new labels."""
    left = np.where(labels < 0)[0]
    out = labels.copy()
    if len(left) < max(2 * mcs, 10):
        return out
    sub = run_hdbscan(reduce(Xc[left], p.dims, p.smooth_k), mcs, max(2, mcs // 2), p.selection)
    offset = int(labels.max()) + 1 if (labels >= 0).any() else 0
    out[left[sub >= 0]] = sub[sub >= 0] + offset
    return out


def kmeans_split(Xc: np.ndarray, idx: np.ndarray, k: int, seed: int = 0) -> np.ndarray:
    """k parts of one cluster's members (labels 0..k-1, aligned with idx)."""
    from sklearn.cluster import KMeans

    return KMeans(n_clusters=k, n_init=4, random_state=seed).fit_predict(Xc[idx])


#: Neighbours consulted when placing a leftover repo.
VOTE_K = 10


def neighbour_vote(Xc: np.ndarray, labels: np.ndarray, k: int = VOTE_K) -> tuple[np.ndarray, np.ndarray]:
    """For each repo without a label: the label most of its k nearest labelled
    neighbours carry, and a confidence = summed cosine of those neighbours / k
    (high only when the neighbours are both close and agree). Labelled repos
    get their own label and confidence 1. Follows the local shape of the data,
    so a broad topic with a loose centre still claims its own fringe."""
    from sklearn.neighbors import NearestNeighbors

    n = len(Xc)
    best = labels.copy()
    conf = np.where(labels >= 0, 1.0, 0.0)
    members = np.where(labels >= 0)[0]
    left = np.where(labels < 0)[0]
    if len(members) == 0 or len(left) == 0:
        return best, conf
    k = max(1, min(k, len(members)))
    dist, ind = NearestNeighbors(n_neighbors=k).fit(Xc[members]).kneighbors(Xc[left])
    sims = 1.0 - dist ** 2 / 2.0          # unit vectors: euclidean -> cosine
    neigh = labels[members][ind]
    for row, i in enumerate(left):
        votes: dict[int, float] = {}
        for lab, s in zip(neigh[row], sims[row]):
            votes[int(lab)] = votes.get(int(lab), 0.0) + max(float(s), 0.0)
        lab = max(votes, key=votes.get)
        best[i] = lab
        conf[i] = votes[lab] / k
    return best, conf
