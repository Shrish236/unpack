"""add session audit fields and suggestion action/priority columns

Revision ID: c5d6e7f8a9b0
Revises: b4c5d6e7f8a9
Create Date: 2026-12-19 21:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c5d6e7f8a9b0"
down_revision: Union[str, Sequence[str], None] = "b4c5d6e7f8a9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "repo_suggestions",
        sa.Column("action", sa.Text(), nullable=False, server_default="edit_existing"),
    )
    op.add_column(
        "repo_suggestions",
        sa.Column("priority", sa.Text(), nullable=False, server_default="must_do"),
    )
    op.add_column(
        "session_insights",
        sa.Column("initial_goal", sa.Text(), nullable=False, server_default=""),
    )
    op.add_column(
        "session_insights",
        sa.Column("final_outcome_achieved", sa.Text(), nullable=False, server_default=""),
    )
    op.add_column(
        "session_insights",
        sa.Column("goal_deviation_summary", sa.Text(), nullable=False, server_default=""),
    )
    op.add_column(
        "session_insights",
        sa.Column(
            "efficiency_audit",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="{}",
        ),
    )
    op.add_column(
        "session_insights",
        sa.Column(
            "session_recommendations",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="[]",
        ),
    )


def downgrade() -> None:
    op.drop_column("session_insights", "session_recommendations")
    op.drop_column("session_insights", "efficiency_audit")
    op.drop_column("session_insights", "goal_deviation_summary")
    op.drop_column("session_insights", "final_outcome_achieved")
    op.drop_column("session_insights", "initial_goal")
    op.drop_column("repo_suggestions", "priority")
    op.drop_column("repo_suggestions", "action")
