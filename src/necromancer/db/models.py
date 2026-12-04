from datetime import datetime
from enum import Enum
from sqlalchemy import (
    BigInteger,
    DateTime,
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

    repos: Mapped[list[Repo]] = relationship(back_populates="domain")
    feed_entries: Mapped[list["DailyFeed"]] = relationship(back_populates="domain")


class DailyFeed(Base):
    __tablename__ = "daily_feed"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    date: Mapped[datetime] = mapped_column(DateTime, index=True)
    domain_id: Mapped[int] = mapped_column(Integer, ForeignKey("domains.id"), index=True)
    repo_id: Mapped[int] = mapped_column(Integer, ForeignKey("repos.id"), index=True)
    rank: Mapped[int] = mapped_column(Integer)
    blurb: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())

    domain: Mapped[Domain] = relationship(back_populates="feed_entries")
    repo: Mapped[Repo] = relationship(back_populates="feed_entries")

    __table_args__ = (
        UniqueConstraint("date", "domain_id", "repo_id", name="uq_daily_feed_date_domain_repo"),
        Index("ix_daily_feed_date_domain_rank", "date", "domain_id", "rank"),
    )


class ShownLog(Base):
    __tablename__ = "shown_log"

    repo_id: Mapped[int] = mapped_column(Integer, ForeignKey("repos.id"), primary_key=True)
    domain_id: Mapped[int] = mapped_column(Integer, ForeignKey("domains.id"), index=True)
    shown_date: Mapped[datetime] = mapped_column(DateTime, index=True)
    recycle_after_days: Mapped[int] = mapped_column(Integer, default=180)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())