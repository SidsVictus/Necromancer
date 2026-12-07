"""Evidence and provenance columns, repeatable shown log, contribution tables.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-05
"""
from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

REPO_COLUMNS = [
    sa.Column("source", sa.String(20), nullable=False, server_default="sampler"),
    sa.Column("sample_stratum", sa.String(80)),
    sa.Column("forks", sa.Integer),
    sa.Column("open_issues", sa.Integer),
    sa.Column("closed_issues", sa.Integer),
    sa.Column("open_prs", sa.Integer),
    sa.Column("merged_prs", sa.Integer),
    sa.Column("releases_count", sa.Integer),
    sa.Column("last_release_at", sa.DateTime),
    sa.Column("commits_last_year", sa.Integer),
    sa.Column("total_commits", sa.Integer),
    sa.Column("recent_issues", sa.Text),
    sa.Column("readme_path", sa.String(120)),
    sa.Column("is_fork", sa.Boolean),
    sa.Column("homepage", sa.String(300)),
    sa.Column("evidence_fetched_at", sa.DateTime),
    sa.Column("classified_by", sa.String(120)),
    sa.Column("prompt_version", sa.String(40)),
    sa.Column("reason", sa.Text),
    sa.Column("confidence", sa.Float),
    sa.Column("classify_attempts", sa.Integer, nullable=False, server_default="0"),
    sa.Column("last_error", sa.Text),
    sa.Column("last_attempt_at", sa.DateTime),
    sa.Column("summary", sa.Text),
    sa.Column("category", sa.String(120)),
    sa.Column("audience", sa.String(200)),
    sa.Column("quality_score", sa.Float),
    sa.Column("quality_parts", sa.Text),
]

DOMAIN_COLUMNS = [
    sa.Column("slug", sa.String(120)),
    sa.Column("keywords", sa.Text),
    sa.Column("blurb", sa.Text),
    sa.Column("name_source", sa.String(20), nullable=False, server_default="auto"),
    sa.Column("eligible_count", sa.Integer, nullable=False, server_default="0"),
]


def upgrade() -> None:
    for col in REPO_COLUMNS:
        op.add_column("repos", col)
    op.create_index("ix_repos_quality_score", "repos", ["quality_score"])
    # Labels made before provenance was recorded: mark them so they can be
    # told apart and re-run later.
    op.execute("UPDATE repos SET classified_by = 'legacy' WHERE status != 'UNKNOWN' AND classified_by IS NULL")

    for col in DOMAIN_COLUMNS:
        op.add_column("domains", col)
    op.create_index("ix_domains_slug", "domains", ["slug"])

    # daily_feed: a pick no longer needs a domain, and a project appears once a day.
    op.rename_table("daily_feed", "daily_feed_old")
    for ix in ("ix_daily_feed_date_domain_rank", "ix_daily_feed_domain_id", "ix_daily_feed_date", "ix_daily_feed_repo_id"):
        op.execute(f"DROP INDEX IF EXISTS {ix}")
    op.create_table(
        "daily_feed",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("date", sa.DateTime, nullable=False),
        sa.Column("domain_id", sa.Integer, sa.ForeignKey("domains.id")),
        sa.Column("repo_id", sa.Integer, sa.ForeignKey("repos.id"), nullable=False),
        sa.Column("rank", sa.Integer, nullable=False),
        sa.Column("blurb", sa.Text),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("slot", sa.String(20), nullable=False, server_default="pick"),
        sa.Column("stars_at_feature", sa.Integer),
        sa.UniqueConstraint("date", "repo_id", name="uq_daily_feed_date_repo"),
    )
    op.execute(
        "INSERT OR IGNORE INTO daily_feed (id, date, domain_id, repo_id, rank, blurb, created_at) "
        "SELECT id, date, domain_id, repo_id, rank, blurb, created_at FROM daily_feed_old"
    )
    op.drop_table("daily_feed_old")
    op.create_index("ix_daily_feed_date_rank", "daily_feed", ["date", "rank"])
    op.create_index("ix_daily_feed_domain_id", "daily_feed", ["domain_id"])
    op.create_index("ix_daily_feed_date", "daily_feed", ["date"])
    op.create_index("ix_daily_feed_repo_id", "daily_feed", ["repo_id"])

    # shown_log: repo_id was the primary key, so a project could only ever be
    # recorded once. Give it its own id.
    op.rename_table("shown_log", "shown_log_old")
    for ix in ("ix_shown_log_shown_date", "ix_shown_log_domain_id"):
        op.execute(f"DROP INDEX IF EXISTS {ix}")
    op.create_table(
        "shown_log",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("repo_id", sa.Integer, sa.ForeignKey("repos.id"), nullable=False),
        sa.Column("domain_id", sa.Integer, sa.ForeignKey("domains.id")),
        sa.Column("shown_date", sa.DateTime, nullable=False),
        sa.Column("recycle_after_days", sa.Integer, nullable=False, server_default="180"),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("repo_id", "shown_date", name="uq_shown_log_repo_date"),
    )
    op.execute(
        "INSERT INTO shown_log (repo_id, domain_id, shown_date, recycle_after_days, created_at) "
        "SELECT repo_id, domain_id, shown_date, recycle_after_days, created_at FROM shown_log_old"
    )
    op.drop_table("shown_log_old")
    op.create_index("ix_shown_log_repo_id", "shown_log", ["repo_id"])
    op.create_index("ix_shown_log_shown_date", "shown_log", ["shown_date"])
    op.create_index("ix_shown_log_domain_id", "shown_log", ["domain_id"])

    op.create_table(
        "users",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("github_id", sa.BigInteger, nullable=False),
        sa.Column("login", sa.String(100), nullable=False),
        sa.Column("avatar_url", sa.String(300)),
        sa.Column("github_created_at", sa.DateTime),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("last_seen_at", sa.DateTime),
        sa.Column("terms_version", sa.String(20)),
        sa.Column("terms_accepted_at", sa.DateTime),
        sa.Column("is_banned", sa.Boolean, nullable=False, server_default="0"),
        sa.Column("is_maintainer", sa.Boolean, nullable=False, server_default="0"),
    )
    op.create_index("ix_users_github_id", "users", ["github_id"], unique=True)
    op.create_index("ix_users_login", "users", ["login"])

    op.create_table(
        "contributions",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("repo_id", sa.Integer, sa.ForeignKey("repos.id")),
        sa.Column("github_id", sa.BigInteger),
        sa.Column("full_name", sa.String(255), nullable=False),
        sa.Column("label", sa.String(20), nullable=False),
        sa.Column("note", sa.Text),
        sa.Column("is_owner", sa.Boolean, nullable=False, server_default="0"),
        sa.Column("stars_at_submit", sa.Integer),
        sa.Column("state", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("looks_needed", sa.Integer, nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("decided_at", sa.DateTime),
        sa.UniqueConstraint("user_id", "full_name", name="uq_contribution_user_repo"),
    )
    for col in ("user_id", "repo_id", "github_id", "full_name", "state", "created_at"):
        op.create_index(f"ix_contributions_{col}", "contributions", [col])

    op.create_table(
        "reviews",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("contribution_id", sa.Integer, sa.ForeignKey("contributions.id"), nullable=False),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("label", sa.String(20), nullable=False),
        sa.Column("agrees", sa.Boolean, nullable=False),
        sa.Column("note", sa.Text),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("contribution_id", "user_id", name="uq_review_contribution_user"),
    )
    op.create_index("ix_reviews_contribution_id", "reviews", ["contribution_id"])
    op.create_index("ix_reviews_user_id", "reviews", ["user_id"])

    op.create_table(
        "medal_awards",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("medal", sa.String(40), nullable=False),
        sa.Column("awarded_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("user_id", "medal", name="uq_medal_user_medal"),
    )
    op.create_index("ix_medal_awards_user_id", "medal_awards", ["user_id"])


def downgrade() -> None:
    raise NotImplementedError(
        "Restore the database from a backup instead: this migration reshapes two tables."
    )
