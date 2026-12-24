"""Who started a session, and the workflow and worktree it is part of.

Revision ID: a0b1c2d3e4f5
Revises: f9a0b1c2d3e4
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a0b1c2d3e4f5"
down_revision: str | None = "f9a0b1c2d3e4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("sessions", sa.Column("run_kind", sa.Text(), nullable=False, server_default="person"))
    op.add_column("sessions", sa.Column("run_id", sa.Text(), nullable=True))
    op.add_column("sessions", sa.Column("run", sa.LargeBinary(), nullable=True))
    op.create_index("ix_sessions_user_run", "sessions", ["user_id", "run_id"])


def downgrade() -> None:
    op.drop_index("ix_sessions_user_run", "sessions")
    for name in ("run", "run_id", "run_kind"):
        op.drop_column("sessions", name)
