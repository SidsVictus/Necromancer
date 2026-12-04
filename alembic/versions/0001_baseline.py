"""Baseline: the four tables as they stood on 2026-12-05.

A database made before migrations existed already has these tables. It is
stamped at this revision instead of running it (see necromancer.db.session).

Revision ID: 0001
Revises:
Create Date: 2026-12-05
"""
from alembic import op
import sqlalchemy as sa

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "domains",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("cluster_id", sa.Integer, nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.Text),
        sa.Column("repo_count", sa.Integer, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
    )
    op.create_index("ix_domains_name", "domains", ["name"])
    op.create_index("ix_domains_cluster_id", "domains", ["cluster_id"], unique=True)

    op.create_table(
        "repos",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("github_id", sa.BigInteger, nullable=False),
        sa.Column("full_name", sa.String(255), nullable=False),
        sa.Column("description", sa.Text),
        sa.Column("stars", sa.Integer, nullable=False),
        sa.Column("language", sa.String(100)),
        sa.Column("topics", sa.Text),
        sa.Column("pushed_at", sa.DateTime),
        sa.Column("created_at", sa.DateTime),
        sa.Column("license", sa.String(100)),
        sa.Column("size_kb", sa.Integer, nullable=False),
        sa.Column("default_branch", sa.String(100)),
        sa.Column("archived", sa.Boolean, nullable=False),
        sa.Column("readme", sa.Text),
        sa.Column("deps", sa.Text),
        sa.Column("embedding_id", sa.String(255)),
        sa.Column("domain_id", sa.Integer, sa.ForeignKey("domains.id")),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("analyzed_at", sa.DateTime),
        sa.Column("fetched_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("file_tree", sa.Text),
    )
    for col, unique in (("status", False), ("stars", False), ("language", False), ("archived", False),
                        ("domain_id", False), ("full_name", False), ("github_id", True), ("pushed_at", False)):
        op.create_index(f"ix_repos_{col}", "repos", [col], unique=unique)

    op.create_table(
        "daily_feed",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("date", sa.DateTime, nullable=False),
        sa.Column("domain_id", sa.Integer, sa.ForeignKey("domains.id"), nullable=False),
        sa.Column("repo_id", sa.Integer, sa.ForeignKey("repos.id"), nullable=False),
        sa.Column("rank", sa.Integer, nullable=False),
        sa.Column("blurb", sa.Text),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.UniqueConstraint("date", "domain_id", "repo_id", name="uq_daily_feed_date_domain_repo"),
    )
    op.create_index("ix_daily_feed_date_domain_rank", "daily_feed", ["date", "domain_id", "rank"])
    op.create_index("ix_daily_feed_domain_id", "daily_feed", ["domain_id"])
    op.create_index("ix_daily_feed_date", "daily_feed", ["date"])
    op.create_index("ix_daily_feed_repo_id", "daily_feed", ["repo_id"])

    op.create_table(
        "shown_log",
        sa.Column("repo_id", sa.Integer, sa.ForeignKey("repos.id"), primary_key=True),
        sa.Column("domain_id", sa.Integer, sa.ForeignKey("domains.id"), nullable=False),
        sa.Column("shown_date", sa.DateTime, nullable=False),
        sa.Column("recycle_after_days", sa.Integer, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
    )
    op.create_index("ix_shown_log_shown_date", "shown_log", ["shown_date"])
    op.create_index("ix_shown_log_domain_id", "shown_log", ["domain_id"])


def downgrade() -> None:
    for table in ("shown_log", "daily_feed", "repos", "domains"):
        op.drop_table(table)
