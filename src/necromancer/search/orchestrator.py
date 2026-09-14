"""Search orchestration — Interpreter + Scout + Curator (Section 9)."""
import json
import asyncio
from dataclasses import dataclass
from typing import Optional
from loguru import logger

from necromancer.config import settings
from necromancer.embeddings.pipeline import EmbeddingPipeline
from necromancer.db.session import get_session
from necromancer.db.models import Repo, RepoStatus


@dataclass
class SearchIntent:
    """Structured query intent from the Interpreter."""
    query: str
    domain: Optional[str] = None
    language: Optional[str] = None
    min_stars: Optional[int] = None


@dataclass
class SearchResult:
    """Final ranked result."""
    full_name: str
    stars: int
    language: str
    status: str
    score: float
    reason: str


async def interpreter(user_query: str) -> SearchIntent:
    """Gemini Flash: parse natural language query into structured intent."""
    # For now, simple keyword extraction — Gemini integration is Phase 2
    return SearchIntent(query=user_query)


def scout(intent: SearchIntent, pipeline: EmbeddingPipeline, top_k: int = 100) -> list[dict]:
    """Vector search + metadata filter on pre-classified repos."""
    filter_dict = {}
    if intent.language:
        filter_dict["language"] = intent.language

    results = pipeline.search(
        query=intent.query,
        top_k=top_k,
        filter_dict=filter_dict if filter_dict else None,
    )
    return results


def filter_eligible(results: list[dict]) -> list[dict]:
    """Section 9: filter to ELIGIBLE repos only (DB filter, not live LLM call)."""
    repo_ids = [r["id"] for r in results]

    with get_session() as session:
        repos = session.query(Repo).filter(
            Repo.github_id.in_([int(rid) for rid in repo_ids]),
            Repo.status.in_([RepoStatus.COMPLETE, RepoStatus.MAINTAINED]),
        ).all()
        eligible_map = {}
        for r in repos:
            # Copy data before session closes
            eligible_map[str(r.github_id)] = {
                "full_name": r.full_name,
                "description": r.description,
                "stars": r.stars,
                "language": r.language,
                "status": r.status,
                "readme": r.readme[:500] if r.readme else None,
            }

    eligible = []
    for r in results:
        if r["id"] in eligible_map:
            r["repo_data"] = eligible_map[r["id"]]
            eligible.append(r)

    return eligible


async def curator(eligible: list[dict], intent: SearchIntent, top_k: int = 10) -> list[SearchResult]:
    """Final ranking — score by distance (lower = more similar)."""
    ranked = []
    for r in eligible[:top_k]:
        score = 1.0 - r.get("distance", 0.5)
        repo_data = r.get("repo_data", {})
        ranked.append(SearchResult(
            full_name=repo_data.get("full_name", "unknown"),
            stars=repo_data.get("stars", 0),
            language=repo_data.get("language", ""),
            status=repo_data.get("status", ""),
            score=score,
            reason=f"Semantic match for: {intent.query}",
        ))
    ranked.sort(key=lambda x: x.score, reverse=True)
    return ranked


async def search(user_query: str, top_k: int = 10) -> list[SearchResult]:
    """Section 9: full search pipeline (~2 LLM calls total)."""
    intent = await interpreter(user_query)
    pipeline = EmbeddingPipeline()
    candidates = scout(intent, pipeline, top_k=100)
    eligible = filter_eligible(candidates)
    ranked = await curator(eligible, intent, top_k=top_k)
    return ranked
