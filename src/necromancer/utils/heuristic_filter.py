"""Rule-based pre-filter that runs before the Archivist.

Owner's rule: the heuristic only catches the obvious. It may decide a repo on
its own in exactly three cases, all of which are facts rather than guesses:

- GitHub says the repo is archived;
- the repo says, in so many words, that it is deprecated or unmaintained;
- the README is a generated link dump.

Everything else goes to the Archivist. The soft signals (no README, no
licence, tiny, WIP words) are still worked out, but only as notes: a small
finished tool with no licence is not abandoned, so they never decide alone.
"""
import re
from dataclasses import dataclass
from typing import Optional

from necromancer.db.models import Repo, RepoStatus
from necromancer.utils.readme_stats import link_dump_reason

SMALL_REPO_THRESHOLD = 50  # KB

#: How much of the README the deprecation check reads. Notices sit at the top.
DEPRECATION_WINDOW = 500


@dataclass
class HeuristicResult:
    status: RepoStatus
    confidence: float
    reasons: list[str]


_SUBJECT = r"(?:this|the) (?:project|repo|repository|package|library|lib|crate|module|gem|tool|plugin|extension|app|application|fork|codebase)"
_DEAD_STATE = (
    r"(?:deprecated|unmaintained|abandoned|archived|discontinued|sunset|"
    r"no longer (?:being )?(?:maintained|supported|developed|updated|under (?:active )?development)|"
    r"not (?:being )?maintained any ?more|"
    r"(?:at|reached) (?:its )?(?:end of life|end-of-life|eol)|"
    r"superseded by)"
)
_TAG = r"[\[(](?:deprecated|unmaintained|no longer maintained|archived)[\])]"

#: Each pattern is a statement about this project, not prose that happens to
#: contain "instead" or "moved to". The old loose patterns ("use .* instead",
#: "moved to .*", "replaced by") matched ordinary sentences and marked live
#: projects DEAD (bug 6.1); they are gone.
DEPRECATION_PATTERNS: list[re.Pattern] = [
    # "This project is deprecated", "The library has been unmaintained since 2021",
    # "This repo is no longer maintained", "This project has reached end of life".
    re.compile(rf"\b{_SUBJECT} (?:is|has been|was|has|is now|has now been) (?:now )?(?:officially )?{_DEAD_STATE}"),
    # "Deprecated in favour of X" names a successor, so it is never a passing remark.
    re.compile(r"\bdeprecated in favou?r of\b"),
    # "I no longer maintain this project" / "we are no longer maintaining this".
    re.compile(r"\b(?:i|we) (?:am|are)? ?no longer (?:maintain|maintaining|support|supporting) (?:this|it)\b"),
    # A line that is only the notice: "# DEPRECATED", "**Unmaintained**", "> ⚠️ No longer maintained".
    re.compile(r"^[\W_]*(?:deprecated|unmaintained|no longer maintained|not maintained)[\W_]*$", re.MULTILINE),
    # A line that opens with the notice: "Superseded by new-lib.", "DEPRECATED: use x".
    re.compile(r"^[\W_]*(?:superseded by|deprecated:|deprecated -|deprecated \u2013|deprecated \u2014)", re.MULTILINE),
    # A tag on a heading, or opening or closing a line: "# foo (deprecated)",
    # "[UNMAINTAINED] foo". Mid-sentence tags ("legacy (deprecated) and csi
    # versions") describe a part of the project, not the project.
    re.compile(rf"^#+ .*{_TAG}", re.MULTILINE),
    re.compile(rf"^[\W_]*{_TAG}", re.MULTILINE),
    re.compile(rf"{_TAG}[\W_]*$", re.MULTILINE),
]


def deprecation_notice(readme: str | None, description: str | None) -> str | None:
    """The matching notice text, or None. Reads the description and the top of the README."""
    texts = [(description or "").lower(), (readme or "")[:DEPRECATION_WINDOW].lower()]
    for text in texts:
        if not text.strip():
            continue
        for pattern in DEPRECATION_PATTERNS:
            m = pattern.search(text)
            if m:
                return m.group(0).strip()
    return None


def _contains_deprecation_notice(readme: str | None, description: str | None) -> bool:
    return deprecation_notice(readme, description) is not None


#: WIP words, matched as whole words or line openers. Plain substrings were
#: too eager: "wip" matched "swipe" and "to-do" matched every todo app.
_WIP_PATTERNS = [
    re.compile(r"\bwork in progress\b"),
    re.compile(r"\bwip\b"),
    re.compile(r"^\W*todo:", re.MULTILINE),
    re.compile(r"\bunder (?:heavy )?construction\b"),
    re.compile(r"\bnot (?:yet )?ready\b"),
    re.compile(r"\balpha version\b"),
]


def _contains_wip_markers(readme: str | None) -> bool:
    if not readme:
        return False
    text = readme.lower()
    return any(p.search(text) for p in _WIP_PATTERNS)


def soft_signals(repo: Repo) -> list[str]:
    """Weak hints worth showing the Archivist. They never decide a status."""
    reasons = []
    if not repo.readme or len(repo.readme.strip()) < 100:
        reasons.append("No README, or under 100 characters")
    if not repo.license:
        reasons.append("No license")
    if not repo.deps:
        reasons.append("No parseable dependency manifest")
    if repo.size_kb is not None and repo.size_kb < SMALL_REPO_THRESHOLD:
        reasons.append(f"Very small repo (<{SMALL_REPO_THRESHOLD}KB)")
    if _contains_wip_markers(repo.readme):
        reasons.append("README contains WIP/TODO markers")
    return reasons


def heuristic_classify(repo: Repo) -> Optional[HeuristicResult]:
    """DEAD or GENERATED for the obvious cases, None for everything else."""
    if getattr(repo, "archived", False):
        return HeuristicResult(RepoStatus.DEAD, 1.0, ["GitHub archived=true"])

    notice = deprecation_notice(repo.readme, repo.description)
    if notice:
        return HeuristicResult(RepoStatus.DEAD, 0.95, [f"Explicit deprecation notice: \"{notice[:80]}\""])

    dump_reason = link_dump_reason(repo.readme)
    if dump_reason:
        return HeuristicResult(RepoStatus.GENERATED, 0.9, [dump_reason])

    return None


def should_skip_llm(result: Optional[HeuristicResult]) -> bool:
    """True when the heuristic's answer is certain enough to stand alone."""
    if result is None:
        return False
    return (
        result.status in (RepoStatus.DEAD, RepoStatus.ABANDONED, RepoStatus.GENERATED)
        and result.confidence > 0.75
    )
