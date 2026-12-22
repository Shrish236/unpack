"""Settings made on the website, and connected tools per session.

Revision ID: e8f9a0b1c2d3
Revises: d7e8f9a0b1c2
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = 'e8f9a0b1c2d3'
down_revision: str | None = 'd7e8f9a0b1c2'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table("server_settings", sa.Column("key", sa.Text(), primary_key=True), sa.Column("value", sa.LargeBinary(), nullable=False))
    op.add_column("sessions", sa.Column("tools", postgresql.JSONB(), nullable=True))
    # "Unknown" was stored as the JSON value null, which "IS NOT NULL" takes for a known value.
    op.execute("UPDATE sessions SET guidance = NULL WHERE jsonb_typeof(guidance) = 'null'")


def downgrade() -> None:
    op.drop_column("sessions", "tools")
    op.drop_table("server_settings")
