"""Add repo_insights table for Tier 2 cross-session repository synthesis.

Revision ID: f2b3c4d5e6a7
Revises: e1a2b3c4d5f6
Create Date: 2026-12-16
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "f2b3c4d5e6a7"
down_revision = "e1a2b3c4d5f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "repo_insights",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("repo_id", sa.BigInteger(), sa.ForeignKey("repos.id"), nullable=False),
        sa.Column("window_sessions", sa.Integer(), nullable=False),
        sa.Column("analyzed_sessions_count", sa.Integer(), nullable=False),
        sa.Column("analyzed_turns_count", sa.Integer(), nullable=False),
        sa.Column("total_credits", sa.Float(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=True),
        sa.Column("executive_summary", sa.Text(), nullable=False),
        sa.Column(
            "pain_points",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="[]",
            nullable=False,
        ),
        sa.Column(
            "context_health",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=True,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_repo_insights_repo_created", "repo_insights", ["repo_id", "created_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_repo_insights_repo_created", table_name="repo_insights")
    op.drop_table("repo_insights")
