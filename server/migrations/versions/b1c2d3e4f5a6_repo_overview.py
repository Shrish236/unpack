"""How sure a repeated problem is, what it is made of, and the AI overview of a repository.

Revision ID: b1c2d3e4f5a6
Revises: a0b1c2d3e4f5
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b1c2d3e4f5a6"
down_revision: str | None = "a0b1c2d3e4f5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("issues", sa.Column("level", sa.Text(), nullable=False, server_default="problem"))
    op.add_column("issues", sa.Column("detail", sa.LargeBinary(), nullable=True))
    op.add_column("repos", sa.Column("overview", sa.LargeBinary(), nullable=True))
    # Results that were stored before are collated in the new way at once.
    op.execute("""INSERT INTO jobs (type, payload, status, attempts, max_attempts, dedupe_key)
                  SELECT 'group_repo', jsonb_build_object('repo_id', id), 'queued', 0, 4, 'group:' || id FROM repos
                  ON CONFLICT DO NOTHING""")


def downgrade() -> None:
    op.drop_column("repos", "overview")
    op.drop_column("issues", "detail")
    op.execute("DELETE FROM jobs WHERE type = 'repo_overview'")
    op.execute("DELETE FROM issues WHERE level <> 'problem' AND NOT EXISTS (SELECT 1 FROM pull_requests p WHERE p.issue_id = issues.id)")
    op.drop_column("issues", "level")
