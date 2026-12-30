"""Database tables.

The schema is owned by the alembic migrations in ``alembic/versions``. When a
column changes here, add a migration there. ``Base.metadata.create_all`` is
still used by the tests, which build throwaway databases from these classes.

All datetimes are stored as naive UTC.
"""
from datetime import datetime
from enum import Enum

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class RepoStatus(str, Enum):
    UNKNOWN = "UNKNOWN"
    COMPLETE = "COMPLETE"
    MAINTAINED = "MAINTAINED"
    ABANDONED = "ABANDONED"
    DEAD = "DEAD"
    GENERATED = "GENERATED"
    #: Too little written down to judge (decision 26): a README we read and found
    #: nearly empty, no real description, no topics. Not a verdict on the project,
    #: so no model gives it and nobody is asked to settle it. Hidden, and put back
    #: in the queue when a later fetch finds more written (github/store.py).
    NOTHING_TO_READ = "NOTHING_TO_READ"


#: Statuses that may be shown to people. Everything else stays in the ground.
ELIGIBLE_STATUSES = (RepoStatus.COMPLETE, RepoStatus.MAINTAINED)
#: Verdicts a model may give against showing a repo. NOTHING_TO_READ is not one.
INELIGIBLE_STATUSES = (RepoStatus.ABANDONED, RepoStatus.DEAD, RepoStatus.GENERATED)


class ContributionState(str, Enum):
    PENDING = "pending"        # waiting for a second look
    CONFIRMED = "confirmed"    # a second person agreed
    DISPUTED = "disputed"      # the second person disagreed, needs a third
    REJECTED = "rejected"      # thrown out (spam, over the star limit, ...)
    WITHDRAWN = "withdrawn"    # taken back by the contributor


class Base(DeclarativeBase):
    pass


class Repo(Base):
    __tablename__ = "repos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    github_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(255), index=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    stars: Mapped[int] = mapped_column(Integer, default=0, index=True)
    language: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    topics: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON array
    pushed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    license: Mapped[str | None] = mapped_column(String(100), nullable=True)
    size_kb: Mapped[int] = mapped_column(Integer, default=0)
    default_branch: Mapped[str | None] = mapped_column(String(100), nullable=True)
    archived: Mapped[bool] = mapped_column(default=False, index=True)
    readme: Mapped[str | None] = mapped_column(Text, nullable=True)
    file_tree: Mapped[str | None] = mapped_column(Text, nullable=True)  # top-level entries
    deps: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON
    embedding_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    domain_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("domains.id"), nullable=True, index=True)
    status: Mapped[RepoStatus] = mapped_column(String(20), default=RepoStatus.UNKNOWN, index=True)
    analyzed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=func.now(), onupdate=func.now())

    # --- Where the row came from -------------------------------------------
    # "sampler" (the stratified fetch), "benchmark", or "community" (someone
    # contributed it through the site).
    source: Mapped[str] = mapped_column(String(20), default="sampler", server_default="sampler")
    # The sampling cell that produced the row, e.g. "Python|50..200|1y-3y".
    sample_stratum: Mapped[str | None] = mapped_column(String(80), nullable=True)

    # --- Evidence the Archivist reads (all nullable: None means "not fetched",
    # never a made-up zero) --------------------------------------------------
    forks: Mapped[int | None] = mapped_column(Integer, nullable=True)
    open_issues: Mapped[int | None] = mapped_column(Integer, nullable=True)
    closed_issues: Mapped[int | None] = mapped_column(Integer, nullable=True)
    open_prs: Mapped[int | None] = mapped_column(Integer, nullable=True)
    merged_prs: Mapped[int | None] = mapped_column(Integer, nullable=True)
    releases_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_release_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    commits_last_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_commits: Mapped[int | None] = mapped_column(Integer, nullable=True)
    recent_issues: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON: a few recent issue titles + state
    readme_path: Mapped[str | None] = mapped_column(String(120), nullable=True)
    is_fork: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    homepage: Mapped[str | None] = mapped_column(String(300), nullable=True)
    evidence_fetched_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # When GitHub stopped finding the repo (deleted or made private). Set by the "still there?" check,
    # cleared by any later fetch that finds it. A gone repo is never shown.
    gone_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # --- Who decided the status, and why -----------------------------------
    classified_by: Mapped[str | None] = mapped_column(String(120), nullable=True)   # "heuristic", "nim:<model>", "community", "legacy"
    prompt_version: Mapped[str | None] = mapped_column(String(40), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    classify_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # --- Extra answers from the same Archivist call ------------------------
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)       # one sentence: what problem it solves
    category: Mapped[str | None] = mapped_column(String(120), nullable=True)
    audience: Mapped[str | None] = mapped_column(String(200), nullable=True)

    # --- Craft score: how well made it looks, with no stars in it ----------
    quality_score: Mapped[float | None] = mapped_column(Float, nullable=True, index=True)
    quality_parts: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON: the parts that add up to the score

    domain: Mapped["Domain"] = relationship(back_populates="repos")
    feed_entries: Mapped[list["DailyFeed"]] = relationship(back_populates="repo")


class Domain(Base):
    __tablename__ = "domains"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    cluster_id: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(100), index=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    repo_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=func.now(), onupdate=func.now())

    slug: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    keywords: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON array, most distinctive first
    blurb: Mapped[str | None] = mapped_column(Text, nullable=True)
    name_source: Mapped[str] = mapped_column(String(20), default="auto", server_default="auto")  # auto | llm | manual
    eligible_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    repos: Mapped[list[Repo]] = relationship(back_populates="domain")
    feed_entries: Mapped[list["DailyFeed"]] = relationship(back_populates="domain")


class DailyFeed(Base):
    """One row per project picked for a day. ``slot`` is "lead" or "pick"."""

    __tablename__ = "daily_feed"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    date: Mapped[datetime] = mapped_column(DateTime, index=True)
    domain_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("domains.id"), nullable=True, index=True)
    repo_id: Mapped[int] = mapped_column(Integer, ForeignKey("repos.id"), index=True)
    rank: Mapped[int] = mapped_column(Integer)
    blurb: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())
    slot: Mapped[str] = mapped_column(String(20), default="pick", server_default="pick")
    # Star count on the day we featured it, so we can measure later whether
    # being surfaced changed anything.
    stars_at_feature: Mapped[int | None] = mapped_column(Integer, nullable=True)

    domain: Mapped[Domain | None] = relationship(back_populates="feed_entries")
    repo: Mapped[Repo] = relationship(back_populates="feed_entries")

    __table_args__ = (
        UniqueConstraint("date", "repo_id", name="uq_daily_feed_date_repo"),
        Index("ix_daily_feed_date_rank", "date", "rank"),
    )


class ShownLog(Base):
    """Every time a project was shown as a daily pick. A project can appear
    here more than once: again after the recycle window has passed."""

    __tablename__ = "shown_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    repo_id: Mapped[int] = mapped_column(Integer, ForeignKey("repos.id"), index=True)
    domain_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("domains.id"), nullable=True, index=True)
    shown_date: Mapped[datetime] = mapped_column(DateTime, index=True)
    recycle_after_days: Mapped[int] = mapped_column(Integer, default=180)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())

    __table_args__ = (
        UniqueConstraint("repo_id", "shown_date", name="uq_shown_log_repo_date"),
    )


# ---------------------------------------------------------------------------
# Contributions: people sign in with GitHub, hand in projects with a label,
# and a second person checks each one before it counts.
# ---------------------------------------------------------------------------

class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    github_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    login: Mapped[str] = mapped_column(String(100), index=True)
    avatar_url: Mapped[str | None] = mapped_column(String(300), nullable=True)
    github_created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    terms_version: Mapped[str | None] = mapped_column(String(20), nullable=True)
    terms_accepted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    is_banned: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    is_maintainer: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")

    contributions: Mapped[list["Contribution"]] = relationship(back_populates="user")


class Contribution(Base):
    """One person's label for one project."""

    __tablename__ = "contributions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), index=True)
    repo_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("repos.id"), nullable=True, index=True)
    github_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
    full_name: Mapped[str] = mapped_column(String(255), index=True)
    label: Mapped[str] = mapped_column(String(20))            # a RepoStatus value, never UNKNOWN
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_owner: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    stars_at_submit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    state: Mapped[str] = mapped_column(String(20), default=ContributionState.PENDING.value, index=True)
    looks_needed: Mapped[int] = mapped_column(Integer, default=1, server_default="1")  # 2 for the contributor's own project
    created_at: Mapped[datetime] = mapped_column(DateTime, default=func.now(), index=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    user: Mapped[User] = relationship(back_populates="contributions")
    reviews: Mapped[list["Review"]] = relationship(back_populates="contribution")

    __table_args__ = (
        UniqueConstraint("user_id", "full_name", name="uq_contribution_user_repo"),
    )


class Review(Base):
    """A second look: another person labels the same project without seeing
    the first label."""

    __tablename__ = "reviews"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    contribution_id: Mapped[int] = mapped_column(Integer, ForeignKey("contributions.id"), index=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), index=True)
    label: Mapped[str] = mapped_column(String(20))
    agrees: Mapped[bool] = mapped_column(Boolean)  # same side of the eligible / ineligible line
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())

    contribution: Mapped[Contribution] = relationship(back_populates="reviews")

    __table_args__ = (
        UniqueConstraint("contribution_id", "user_id", name="uq_review_contribution_user"),
    )


class MedalAward(Base):
    __tablename__ = "medal_awards"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), index=True)
    medal: Mapped[str] = mapped_column(String(40))
    awarded_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())

    __table_args__ = (
        UniqueConstraint("user_id", "medal", name="uq_medal_user_medal"),
    )
