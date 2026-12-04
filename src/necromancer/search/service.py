"""Hybrid search over eligible repos: vector search plus FTS5 keyword search,
merged with reciprocal rank fusion. No star weight anywhere.

The API imports ``search_repos``, ``similar_repos`` and ``warm``. Everything
here is safe to call from several threads: sessions are per call, the model
is loaded once and guarded by a lock, and the Chroma client is shared.
"""
from __future__ import annotations

import re
import threading
from typing import Any, Callable

import numpy as np
from loguru import logger
from sqlalchemy import select

from necromancer.db.models import ELIGIBLE_STATUSES, Domain, Repo
from necromancer.embeddings import store
from necromancer.embeddings.model import get_embedder
from necromancer.embeddings.text import clean_inline, parse_topics, readme_prose, truncate
from necromancer.search import fts
from necromancer.search.query import parse_query, terms_of

#: Reciprocal rank fusion constant (the usual 60): damps the gap between rank 1 and rank 2.
RRF_K = 60
#: How many candidates each ranking contributes before fusion.
POOL = 200
#: Below this cosine similarity a vector hit is not shown on its own (no keyword match).
MIN_VECTOR_SIMILARITY = 0.25
#: Query-to-repo cosine mapped onto 0..1 between these two values (all-MiniLM:
#: unrelated pairs sit near 0.2-0.3, a close match is above 0.65). Set by
#: reading 24 real queries: hits under 0.3 were never on topic.
VECTOR_LOW, VECTOR_HIGH = 0.3, 0.65
#: Hits below this relevance are dropped: fewer honest results beat padding.
#: Measured on the same queries: above it hits are mostly on topic, below it
#: mostly a shared common word ("Elden Ring save file manager" for "terminal
#: file manager").
MIN_RELEVANCE = 0.45

_ELIGIBLE = [s.value for s in ELIGIBLE_STATUSES]
_session_factory: Callable | None = None
_ready_lock = threading.Lock()
_fts_checked = False


def configure(session_factory: Callable | None = None) -> None:
    """Point the service at another database (tests)."""
    global _session_factory, _fts_checked
    _session_factory = session_factory
    _fts_checked = False


def _sessions():
    if _session_factory is not None:
        return _session_factory
    from necromancer.db.session import get_session

    return get_session


def _ensure_fts() -> None:
    """Build the keyword index on first use if it does not exist yet."""
    global _fts_checked
    if _fts_checked:
        return
    with _ready_lock:
        if _fts_checked:
            return
        factory = _sessions()
        with factory() as session:
            empty = fts.row_count(session) == 0
        if empty:
            fts.sync_fts(factory)
        _fts_checked = True


def warm() -> None:
    """Load the model, open the vector store and make sure the keyword index
    exists, so the first search is not slow."""
    get_embedder().encode(["warm up"])
    store.get_collection()
    _ensure_fts()


# --- Public repo shape -------------------------------------------------------

def _repo_slug(full_name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (full_name or "").lower()).strip("-")


def _fallback_public(repo: Repo, domain_slug: str | None) -> dict:
    """Minimal stand-in until necromancer.export.shape exists."""
    owner, _, name = (repo.full_name or "").partition("/")
    status = repo.status.value if hasattr(repo.status, "value") else repo.status
    return {
        "id": _repo_slug(repo.full_name),
        "full_name": repo.full_name,
        "owner": owner,
        "name": name,
        "url": f"https://github.com/{repo.full_name}",
        "description": repo.description,
        "epitaph": clean_inline(repo.summary) or clean_inline(repo.description),
        "language": repo.language,
        "stars": repo.stars,
        "topics": parse_topics(repo.topics)[:8],
        "status": status,
        "domain": domain_slug,
    }


def _public(repo: Repo, domain_slug: str | None) -> dict:
    try:
        from necromancer.export.shape import public_repo
    except ModuleNotFoundError as exc:
        if exc.name and exc.name.startswith("necromancer.export"):
            return _fallback_public(repo, domain_slug)
        raise
    except ImportError:
        return _fallback_public(repo, domain_slug)
    return public_repo(repo, domain_slug=domain_slug)


# --- Candidates ------------------------------------------------------------------

def _corpus_languages(session) -> dict[str, str]:
    rows = session.execute(select(Repo.language).where(Repo.language.is_not(None)).distinct()).scalars()
    return {lang.lower(): lang for lang in rows if lang}


def _candidates(session, languages: list[str], domain: str | None) -> dict[int, int]:
    """{github_id: repo id} for eligible repos passing the filters."""
    q = select(Repo.id, Repo.github_id).where(Repo.status.in_(_ELIGIBLE))
    if languages:
        q = q.where(Repo.language.in_(languages))
    if domain:
        q = q.join(Domain, Repo.domain_id == Domain.id).where(Domain.slug == domain)
    return {int(gid): int(rid) for rid, gid in session.execute(q).all()}


def _vector_ranking(qvec: np.ndarray, allowed: dict[int, int], languages: list[str], domain: str | None,
                    n: int) -> list[tuple[int, float]]:
    """[(repo id, cosine similarity)] best first, limited to ``allowed``."""
    collection = store.get_collection()
    total = collection.count()
    if total == 0 or not allowed:
        return []
    where: dict[str, Any] | None = None
    clauses = []
    if languages:
        clauses.append({"language": {"$in": languages}})
    if domain:
        clauses.append({"domain": domain})
    if len(clauses) == 1:
        where = clauses[0]
    elif clauses:
        where = {"$and": clauses}
    # Ask for more than needed: eligibility is checked against the database.
    want = min(total, max(n * 4, 400))
    try:
        res = collection.query(query_embeddings=[qvec.tolist()], n_results=want, where=where, include=["distances"])
    except Exception as exc:  # stale metadata or an empty filtered set
        logger.debug(f"Filtered vector query failed ({exc}); retrying unfiltered")
        res = collection.query(query_embeddings=[qvec.tolist()], n_results=min(total, want * 3), include=["distances"])
    out = []
    for key, dist in zip(res["ids"][0], res["distances"][0]):
        try:
            rid = allowed.get(int(key))
        except ValueError:
            continue
        if rid is not None:
            out.append((rid, 1.0 - float(dist)))
    # Small filtered sets that the index search missed: score them directly.
    if len(out) < min(n, len(allowed)) and len(allowed) <= 5000:
        seen = {rid for rid, _ in out}
        rest = [str(g) for g, rid in allowed.items() if rid not in seen]
        keys, vecs = store.fetch_vectors(collection, rest)
        if len(keys):
            sims = vecs @ qvec / np.maximum(np.linalg.norm(vecs, axis=1), 1e-9)
            out += [(allowed[int(k)], float(s)) for k, s in zip(keys, sims)]
            out.sort(key=lambda t: -t[1])
    return out[:n]


def _fuse(rankings: list[list[int]], weights: list[float]) -> dict[int, float]:
    scores: dict[int, float] = {}
    for ranking, w in zip(rankings, weights):
        for rank, rid in enumerate(ranking):
            scores[rid] = scores.get(rid, 0.0) + w / (RRF_K + rank + 1)
    return scores


# --- Why ----------------------------------------------------------------------------

_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def _stem(word: str) -> str:
    w = word.lower()
    for suffix in ("ing", "ies", "es", "ed", "s"):
        if w.endswith(suffix) and len(w) - len(suffix) >= 3:
            return w[: -len(suffix)]
    return w


def _word_hits(terms: list[str], fields: dict[str, str]) -> list[tuple[str, list[str]]]:
    """[(field, [terms found])] in field order."""
    out = []
    for field, text in fields.items():
        if not text:
            continue
        words = {_stem(w) for w in re.findall(r"[\w+#.-]+", text.lower())}
        found = [t for t in terms if _stem(t) in words]
        if found:
            out.append((field, found))
    return out


def _sentences(repo: Repo) -> list[str]:
    out = []
    for text in (clean_inline(repo.summary), clean_inline(repo.description)):
        if text:
            out.append(text)
    for para in readme_prose(repo.readme, max_words=80):
        out += [s for s in _SENTENCE.split(para) if len(s.split()) >= 4]
    return [s for s in dict.fromkeys(out) if s][:8]


def _quote(words: list[str]) -> str:
    q = [f"“{w}”" for w in words]
    return q[0] if len(q) == 1 else ", ".join(q[:-1]) + " and " + q[-1]


def _why(repo: Repo, terms: list[str], best_sentence: str | None, matched_name: bool) -> str:
    hits = _word_hits(terms, _strong_fields(repo))
    parts = []
    if matched_name:
        parts.append("Name matches the search")
    elif hits:
        field, found = hits[0]
        where = {"name": "its name", "description": "its description", "topics": "its topics",
                 "summary": "its summary"}[field]
        parts.append(f"Has {_quote(found[:3])} in {where}")
    elif terms and repo.readme:
        found = [h for _f, h in _word_hits(terms, {"readme": repo.readme[:20000]})]
        if found:
            parts.append(f"README mentions {_quote(found[0][:3])}")
    if best_sentence:
        parts.append(f"closest line: “{truncate(best_sentence, 120)}”")
    if not parts:
        return "Similar in meaning to the search."
    text = "; ".join(parts)
    return text[0].upper() + text[1:] + ("" if text.endswith(("”", ".")) else ".")


# --- Public functions ------------------------------------------------------------

def _strong_fields(repo: Repo) -> dict[str, str]:
    return {
        "name": (repo.full_name or "").replace("/", " ").replace("-", " ").replace("_", " "),
        "description": clean_inline(repo.description),
        "topics": " ".join(t.replace("-", " ") for t in parse_topics(repo.topics)),
        "summary": clean_inline(repo.summary),
    }


def relevance(cosine: float, strong_share: float, any_share: float, exact_name: bool) -> float:
    """How well a repo answers the query, 0..1, from two independent signals.

    Meaning: the query-to-repo cosine, rescaled. Words: the share of query
    words found in the name, description, topics or summary, with words found
    only in the README worth much less. Combined as a noisy OR, so either
    signal alone can carry a hit and both together score higher. Word shares
    are squared: matching two of three words is usually a shared common word,
    not two thirds of an answer."""
    if exact_name:
        return 1.0
    v = min(1.0, max(0.0, (cosine - VECTOR_LOW) / (VECTOR_HIGH - VECTOR_LOW)))
    k = 0.75 * strong_share**2 + 0.25 * any_share**2
    return 1.0 - (1.0 - v) * (1.0 - 0.8 * k)


def search_repos(query: str, *, language: str | None = None, domain: str | None = None, limit: int = 10,
                 _explain: bool = False) -> list[dict]:
    """Eligible repos for a free-text query: [{repo, score (0..1), why}], best
    first. Only hits with relevance of at least ``MIN_RELEVANCE`` come back,
    so a query with nothing good returns few results or none."""
    limit = max(1, min(int(limit or 10), 100))
    parsed = parse_query(query or "")
    if not parsed.original:
        return []
    _ensure_fts()
    factory = _sessions()
    with factory() as session:
        known = _corpus_languages(session)
        hinted = [known[l.lower()] for l in parsed.languages if l.lower() in known]
        if language:
            languages = [known.get(language.strip().lower(), language.strip())]
        else:
            languages = hinted
        if languages:
            text_query, terms = parsed.text, parsed.terms
        else:
            # No usable language hint: search the words exactly as typed.
            text_query, terms = parsed.original, terms_of(parsed.original)
        allowed = _candidates(session, languages, domain)
        if not allowed:
            return []
        allowed_ids = set(allowed.values())
        keyword = fts.keyword_search(session, terms, allowed_ids, limit=POOL) if terms else []

    embedder = get_embedder()
    qvec = embedder.encode([text_query])[0]
    vector = _vector_ranking(qvec, allowed, languages, domain, POOL)
    sims = dict(vector)
    vector_ranked = [rid for rid, s in vector if s >= MIN_VECTOR_SIMILARITY]
    keyword_ranked = [rid for rid, _score, _tier in keyword]

    # Exact name: someone typing "protobuf" wants the repo called protobuf first.
    wanted_name = re.sub(r"[^a-z0-9]+", "", parsed.original.lower())
    with factory() as session:
        names = {}
        if wanted_name and len(wanted_name) >= 3:
            ids = set(vector_ranked) | set(keyword_ranked)
            for rid, full in session.execute(select(Repo.id, Repo.full_name).where(Repo.id.in_(ids))).all():
                names[rid] = re.sub(r"[^a-z0-9]+", "", full.rsplit("/", 1)[-1].lower())
        exact = set(rid for rid in keyword_ranked + vector_ranked if names.get(rid) == wanted_name)
    fused = _fuse([vector_ranked, keyword_ranked, [r for r in keyword_ranked + vector_ranked if r in exact]],
                  [1.0, 1.0, 2.0])
    if not fused:
        return []
    pool = sorted(fused, key=lambda rid: (-fused[rid], -sims.get(rid, 0.0)))[: max(limit * 3, 30)]

    results: list[dict] = []
    with factory() as session:
        repos = {r.id: r for r in session.query(Repo).filter(Repo.id.in_(pool)).all()}
        slugs = {d.id: d.slug for d in session.query(Domain).all()}
        # Keyword-only hits have no cosine yet: score them directly.
        need = [rid for rid in pool if rid not in sims and rid in repos]
        if need:
            keys, vecs = store.fetch_vectors(store.get_collection(), [str(repos[r].github_id) for r in need])
            by_gid = {repos[r].github_id: r for r in need}
            for k, v in zip(keys, vecs):
                sims[by_gid[int(k)]] = float(v @ qvec / max(np.linalg.norm(v), 1e-9))
        tier_of = {rid: tier for rid, _score, tier in keyword}
        scored = []
        for rid in pool:
            repo = repos.get(rid)
            if repo is None:
                continue
            strong = {t for _f, found in _word_hits(terms, _strong_fields(repo)) for t in found}
            strong_share = len(strong) / len(terms) if terms else 0.0
            tier = tier_of.get(rid)
            any_share = 1.0 if tier in (0, 1) else (max(strong_share, 0.5) if tier is not None else strong_share)
            rel = relevance(sims.get(rid, 0.0), strong_share, any_share, rid in exact)
            scored.append((rel, fused[rid], rid, strong_share, tier))
        scored.sort(key=lambda t: (-t[0], -t[1]))
        kept = [t for t in scored if _explain or t[0] >= MIN_RELEVANCE][:limit]

        # Pick the sentence closest to the query, for each hit, in one model call.
        sentences = {rid: _sentences(repos[rid]) for _r, _f, rid, _s, _t in kept}
        flat = [(rid, s) for rid, ss in sentences.items() for s in ss]
        best: dict[int, tuple[float, str]] = {}
        if flat:
            vecs = embedder.encode([s for _, s in flat])
            for (rid, s), v in zip(flat, vecs @ qvec):
                if rid not in best or v > best[rid][0]:
                    best[rid] = (float(v), s)
        for rel, _f, rid, strong_share, tier in kept:
            repo = repos[rid]
            hit = {
                "repo": _public(repo, slugs.get(repo.domain_id)),
                "score": round(rel, 3),
                "why": _why(repo, terms, best.get(rid, (0, None))[1], rid in exact),
            }
            if _explain:
                hit["signals"] = {"cosine": round(sims.get(rid, 0.0), 3), "strong": round(strong_share, 2),
                                  "tier": tier, "rrf": round(fused[rid] / (2.0 / (RRF_K + 1)), 3)}
            results.append(hit)
    return results


def similar_repos(full_name: str, limit: int = 6) -> list[dict]:
    """Eligible repos closest in meaning to the given one (public shape)."""
    limit = max(1, min(int(limit or 6), 50))
    factory = _sessions()
    with factory() as session:
        repo = session.query(Repo).filter(Repo.full_name == full_name).first()
        if repo is None:
            repo = session.query(Repo).filter(Repo.full_name.ilike(full_name)).first()
        if repo is None:
            return []
        key, own_id = str(repo.github_id), repo.id
        allowed = _candidates(session, [], None)
    collection = store.get_collection()
    keys, vecs = store.fetch_vectors(collection, [key])
    if not len(keys):
        return []
    allowed.pop(int(key), None)
    ranked = _vector_ranking(vecs[0], allowed, [], None, limit * 3)
    ids = [rid for rid, _ in ranked if rid != own_id][:limit]
    with factory() as session:
        repos = {r.id: r for r in session.query(Repo).filter(Repo.id.in_(ids)).all()}
        slugs = {d.id: d.slug for d in session.query(Domain).all()}
        return [_public(repos[i], slugs.get(repos[i].domain_id)) for i in ids if i in repos]
