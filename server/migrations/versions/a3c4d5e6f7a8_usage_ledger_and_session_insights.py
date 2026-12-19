"""Add session_insights and analysis_llm_runs tables for Tier 2 collation and universal usage tracking.

Revision ID: a3c4d5e6f7a8
Revises: f2b3c4d5e6a7
Create Date: 2026-12-19
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a3c4d5e6f7a8"
down_revision = "f2b3c4d5e6a7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "session_insights",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("repo_id", sa.BigInteger(), sa.ForeignKey("repos.id"), nullable=False),
        sa.Column(
            "session_id",
            sa.BigInteger(),
            sa.ForeignKey("agent_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("turns_analyzed", sa.Integer(), nullable=False),
        sa.Column("human_interventions", sa.Integer(), nullable=False),
        sa.Column("total_credits", sa.Float(), nullable=False),
        sa.Column("peak_context_pct", sa.Float(), nullable=True),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("session_summary", sa.Text(), nullable=False),
        sa.Column("path_assessment", sa.Text(), nullable=False),
        sa.Column(
            "confusion_and_loops",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="[]",
            nullable=False,
        ),
        sa.Column("human_guidance_summary", sa.Text(), nullable=False),
        sa.Column(
            "skills_assessment",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        sa.Column(
            "steering_assessment",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        sa.Column(
            "context_verdict",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        sa.Column(
            "collated_findings",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="[]",
            nullable=False,
        ),
        sa.Column("model_id", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=True,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=True,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("session_id"),
    )
    op.create_index("ix_session_insights_repo_updated", "session_insights", ["repo_id", "updated_at"], unique=False)

    op.create_table(
        "analysis_llm_runs",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("repo_id", sa.BigInteger(), sa.ForeignKey("repos.id"), nullable=True),
        sa.Column(
            "session_id",
            sa.BigInteger(),
            sa.ForeignKey("agent_sessions.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "turn_id",
            sa.BigInteger(),
            sa.ForeignKey("turns.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("backend", sa.Text(), nullable=False),
        sa.Column("execution_mode", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("effort", sa.Text(), nullable=True),
        sa.Column("prompt_version", sa.Integer(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("billing_unit", sa.Text(), nullable=False),
        sa.Column("credits_used", sa.Float(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("thinking_tokens", sa.Integer(), nullable=True),
        sa.Column("cached_tokens", sa.Integer(), nullable=True),
        sa.Column("estimated_cost_usd", sa.Float(), nullable=True),
        sa.Column("mcp_tool_calls", sa.Integer(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("external_run_id", sa.Text(), nullable=True),
        sa.Column("request_hash", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=True,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_analysis_llm_runs_repo_created", "analysis_llm_runs", ["repo_id", "created_at"], unique=False)
    op.create_index("ix_analysis_llm_runs_scope_created", "analysis_llm_runs", ["scope", "created_at"], unique=False)
    op.create_index("ix_analysis_llm_runs_session", "analysis_llm_runs", ["session_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_analysis_llm_runs_session", table_name="analysis_llm_runs")
    op.drop_index("ix_analysis_llm_runs_scope_created", table_name="analysis_llm_runs")
    op.drop_index("ix_analysis_llm_runs_repo_created", table_name="analysis_llm_runs")
    op.drop_table("analysis_llm_runs")
    op.drop_index("ix_session_insights_repo_updated", table_name="session_insights")
    op.drop_table("session_insights")
