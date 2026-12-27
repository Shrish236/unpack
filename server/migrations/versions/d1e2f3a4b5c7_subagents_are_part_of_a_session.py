"""A subagent's session is part of the session that started it. Filled in when a laptop sends its sessions once more.

Revision ID: d1e2f3a4b5c7
Revises: c9d0e1f2a3b5
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d1e2f3a4b5c7"
down_revision: str | None = "c9d0e1f2a3b5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("sessions", sa.Column("part_of", sa.BigInteger(), sa.ForeignKey("sessions.id", ondelete="CASCADE"), nullable=True))
    op.create_index("ix_sessions_part_of", "sessions", ["part_of"])


def downgrade() -> None:
    op.drop_index("ix_sessions_part_of", "sessions")
    op.drop_column("sessions", "part_of")
