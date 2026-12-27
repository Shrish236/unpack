"""A repeated problem also keeps what its cases have in common underneath.

Revision ID: c9d0e1f2a3b5
Revises: b8c9d0e1f2a4
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c9d0e1f2a3b5"
down_revision: str | None = "b8c9d0e1f2a4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("issues", sa.Column("under", sa.LargeBinary(), nullable=True))


def downgrade() -> None:
    op.drop_column("issues", "under")
