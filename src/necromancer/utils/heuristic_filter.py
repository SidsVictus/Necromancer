import re
import json
from datetime import datetime, timezone
from typing import Optional
from dataclasses import dataclass

from necromancer.db.models import Repo, RepoStatus
from necromancer.utils.readme_stats import link_dump_reason

SMALL_REPO_THRESHOLD = 50  # KB


@dataclass
class HeuristicResult:
    status: RepoStatus
    confidence: float
    reasons: list[str]


def _contains_deprecation_notice(readme: str | None, description: str | None) -> bool:
    """Check first 500 chars for explicit deprecation/supersession."""
    deprecated_markers = [
        "this project is deprecated",
        "this project is no longer maintained",
        "this project has been deprecated",
        "this project is unmaintained",
        "this project is abandoned",
        "this project is archived",
        "this project has been archived",
        "this project has been sunset",
        "this project has reached end of life",
        "this project has reached eol",
        "deprecated in favor of",
        "superseded by",
        "use .* instead",
        "moved to .*",
        "successor is",
        "replaced by",
    ]
    readme_start = (readme or "")[:500]
    text_to_check = (description or "") + " " + readme_start
    text_lower = text_to_check.lower()
    for marker in deprecated_markers:
        if ".*" in marker:
            if re.search(marker, text_lower):
                return True
        elif marker in text_lower:
            return True
    return False


def _contains_wip_markers(readme: str | None) -> bool:
    """Check README for WIP/TODO markers."""
    if not readme:
        return False
    readme_lower = readme.lower()
    wip_markers = [
        "work in progress", "wip", "todo:", "to-do",
        "under construction", "not ready", "alpha version",
        "pre-release", "experimental",
    ]
    return any(m in readme_lower for m in wip_markers)


def heuristic_classify(repo: Repo) -> Optional[HeuristicResult]:
    """
    Fast rule-based pre-filter (reference Section 2).

    Returns:
        HeuristicResult with DEAD/ABANDONED/GENERATED for obvious cases (skip LLM).
        None if inconclusive (pass to LLM).
    """
    # Hard short-circuits — skip LLM entirely
    if getattr(repo, 'archived', False):
        return HeuristicResult(RepoStatus.DEAD, 1.0, ["GitHub archived=true"])

    if _contains_deprecation_notice(repo.readme, repo.description):
        return HeuristicResult(RepoStatus.DEAD, 0.95, ["Explicit deprecation/supersession notice"])

    dump_reason = link_dump_reason(repo.readme)
    if dump_reason:
        return HeuristicResult(RepoStatus.GENERATED, 0.9, [dump_reason])

    # Soft signals — count, don't hard-decide alone
    signals = 0
    reasons = []

    if not repo.readme or len(repo.readme.strip()) < 100:
        signals += 1
        reasons.append("No/substantial README")

    if not repo.license:
        signals += 1
        reasons.append("No license")

    if not repo.deps:
        signals += 1
        reasons.append("No parseable dependency manifest")

    if repo.size_kb is not None and repo.size_kb < SMALL_REPO_THRESHOLD:
        signals += 1
        reasons.append(f"Very small repo (<{SMALL_REPO_THRESHOLD}KB)")

    if _contains_wip_markers(repo.readme):
        signals += 1
        reasons.append("README contains WIP/TODO markers")

    if signals >= 3:
        return HeuristicResult(RepoStatus.ABANDONED, 0.7, reasons)

    # Inconclusive — pass to LLM
    return None


def should_skip_llm(result: Optional[HeuristicResult]) -> bool:
    """Return True if we can confidently skip LLM classification."""
    if result is None:
        return False
    return (
        result.status in (RepoStatus.DEAD, RepoStatus.ABANDONED, RepoStatus.GENERATED)
        and result.confidence > 0.75
    )
