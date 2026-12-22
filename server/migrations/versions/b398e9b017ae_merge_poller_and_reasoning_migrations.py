"""merge poller and reasoning migrations

Revision ID: b398e9b017ae
Revises: 2a4f8b9c1d3e, 412bc53b2425
Create Date: 2026-11-20 07:26:29.387771
"""
from collections.abc import Sequence

revision: str = 'b398e9b017ae'
down_revision: str | None = ('2a4f8b9c1d3e', '412bc53b2425')
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
