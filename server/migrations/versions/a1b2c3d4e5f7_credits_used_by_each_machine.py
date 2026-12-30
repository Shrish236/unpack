"""Each machine reports what its AI has cost.

Revision ID: a1b2c3d4e5f7
Revises: d1e2f3a4b5c7
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a1b2c3d4e5f7"
down_revision: str | None = "d1e2f3a4b5c7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("devices", sa.Column("credits", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("devices", "credits")
