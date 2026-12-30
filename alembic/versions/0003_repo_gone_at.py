"""repos.gone_at: when GitHub stopped finding the repo (deleted or made private).

A repo with gone_at set is never shown on the site. A later fetch that finds it again clears it.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-29
"""
from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("repos", sa.Column("gone_at", sa.DateTime))


def downgrade() -> None:
    op.drop_column("repos", "gone_at")
