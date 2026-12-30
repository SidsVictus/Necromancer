"""Write what the GraphQL client fetched into ``repos`` rows.

Two rules hold throughout:
- None means "not fetched". A count we did not get stays None, never 0.
- A stored text (README, file tree, description, ...) is never replaced with
  nothing. A refresh that finds no README keeps the one we already have.
"""
import json
from datetime import datetime, timezone

from necromancer.db.models import Repo, RepoStatus
from necromancer.utils.deps import parse_dependencies
from necromancer.utils.repo_kind import too_little_to_judge


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def parse_github_dt(value: str | None) -> datetime | None:
    """GitHub's ISO timestamp as naive UTC, or None."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def parse_manifests(raw_json: str | None) -> dict:
    """{filename: raw text} as JSON  ->  {filename: parsed deps}. Unparseable files are dropped."""
    if not raw_json:
        return {}
    try:
        raw = json.loads(raw_json)
    except (json.JSONDecodeError, TypeError):
        return {}
    parsed = {}
    for fname, content in raw.items():
        if content:
            result = parse_dependencies(fname, content)
            if result:
                parsed[fname] = result
    return parsed


#: Evidence columns copied as they are (None stays None).
EVIDENCE_FIELDS = (
    "forks", "open_issues", "closed_issues", "open_prs", "merged_prs",
    "releases_count", "commits_last_year", "total_commits", "is_fork",
)

#: Text columns that are only ever replaced by something non-empty.
KEEP_IF_MISSING = ("description", "homepage", "license", "default_branch", "language", "full_name", "file_tree")


def apply_fetched(repo: Repo, data: dict, now: datetime | None = None) -> None:
    """Copy a parsed GraphQL answer onto an existing or new row."""
    now = now or utcnow()
    repo.gone_at = None  # GitHub just answered for it, so it is there

    for field in EVIDENCE_FIELDS:
        setattr(repo, field, data.get(field))
    repo.last_release_at = parse_github_dt(data.get("last_release_at"))
    recent = data.get("recent_issues")
    repo.recent_issues = json.dumps(recent, ensure_ascii=False) if recent is not None else None

    for field in KEEP_IF_MISSING:
        value = data.get(field)
        if value:
            setattr(repo, field, value[:300] if field == "homepage" else value)

    if data.get("stars") is not None:
        repo.stars = data["stars"]
    if data.get("size_kb") is not None:
        repo.size_kb = data["size_kb"]
    if data.get("archived") is not None:
        repo.archived = bool(data["archived"])
    for field in ("pushed_at", "created_at"):
        dt = parse_github_dt(data.get(field))
        if dt is not None:
            setattr(repo, field, dt)
    if data.get("topics") is not None:
        repo.topics = json.dumps(data["topics"])

    if data.get("readme"):
        repo.readme = data["readme"]
        repo.readme_path = data.get("readme_path")

    # Manifests: the fetch is now labelled correctly (bug 6.4), so a fresh
    # answer replaces whatever was there. An empty answer leaves old data be.
    deps = parse_manifests(data.get("deps"))
    if deps:
        repo.deps = json.dumps(deps)

    repo.evidence_fetched_at = now
    requeue_if_now_readable(repo)


def requeue_if_now_readable(repo: Repo) -> bool:
    """Put a "too little to judge" repo back in the queue once more is written down (decision 26).

    The row goes back to never judged (attempts reset too), so the next classify
    run reads it like a new repo. Returns True when it did.
    """
    status = getattr(repo.status, "value", repo.status)
    if status != RepoStatus.NOTHING_TO_READ.value or too_little_to_judge(repo) is not None:
        return False
    repo.status = RepoStatus.UNKNOWN.value
    repo.classified_by = None
    repo.reason = None
    repo.confidence = None
    repo.prompt_version = None
    repo.analyzed_at = None
    repo.classify_attempts = 0
    repo.last_error = None
    return True


def new_repo(data: dict, *, stratum: str | None, source: str = "sampler", now: datetime | None = None) -> Repo:
    """A fresh UNKNOWN row from a parsed answer. Nothing is classified here."""
    now = now or utcnow()
    repo = Repo(
        github_id=data["github_id"],
        full_name=data["full_name"],
        stars=data.get("stars") or 0,
        size_kb=data.get("size_kb") or 0,
        archived=bool(data.get("archived")),
        status=RepoStatus.UNKNOWN,
        source=source,
        sample_stratum=stratum,
        fetched_at=now,
        classify_attempts=0,
    )
    apply_fetched(repo, data, now)
    return repo
