"""The daily credit limit follows the server's setting until a person chooses their own.

Revision ID: f9a0b1c2d3e4
Revises: e8f9a0b1c2d3
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f9a0b1c2d3e4"
down_revision: str | None = "e8f9a0b1c2d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("users", "daily_credits", existing_type=sa.Float(), nullable=True, server_default=None)
    op.execute("UPDATE users SET daily_credits = NULL WHERE daily_credits = 1")  # 1 was the default, not a choice


def downgrade() -> None:
    op.execute("UPDATE users SET daily_credits = 1 WHERE daily_credits IS NULL")
    op.alter_column("users", "daily_credits", existing_type=sa.Float(), nullable=False, server_default="1")
