"""A session may have to do with several repositories: where it worked, and where its agent and rules come from.

Revision ID: b8c9d0e1f2a4
Revises: b1c2d3e4f5a6
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b8c9d0e1f2a4"
down_revision: str | None = "b1c2d3e4f5a6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "session_repos",
        sa.Column("session_id", sa.BigInteger(), sa.ForeignKey("sessions.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("repo_id", sa.BigInteger(), sa.ForeignKey("repos.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("agent", sa.Boolean(), nullable=False),
    )
    op.create_index("ix_session_repos_repo_id", "session_repos", ["repo_id"])
    op.add_column("sessions", sa.Column("places", sa.LargeBinary(), nullable=True))
    op.add_column("findings", sa.Column("repo_id", sa.BigInteger(), sa.ForeignKey("repos.id", ondelete="SET NULL"), nullable=True))
    op.execute("UPDATE findings SET repo_id = sessions.repo_id FROM sessions WHERE sessions.id = findings.session_id")
    op.create_index("ix_findings_repo_id", "findings", ["repo_id"])


def downgrade() -> None:
    op.drop_index("ix_findings_repo_id", "findings")
    op.drop_column("findings", "repo_id")
    op.drop_column("sessions", "places")
    op.drop_table("session_repos")
