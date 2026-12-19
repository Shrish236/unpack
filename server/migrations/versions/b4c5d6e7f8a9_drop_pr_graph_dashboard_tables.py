"""drop legacy PR analysis, code graph, and executive/governance dashboard tables

Revision ID: b4c5d6e7f8a9
Revises: a3c4d5e6f7a8
Create Date: 2026-12-19 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op

revision: str = "b4c5d6e7f8a9"
down_revision: Union[str, Sequence[str], None] = "a3c4d5e6f7a8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_LEGACY_TABLES = (
    # Governance & exec/team mock dashboard tables
    "gov_evidence",
    "gov_candidates",
    "gov_policies",
    "gov_skill_rules",
    "gov_history",
    "consistency_rows",
    "consistency_items",
    "team_area_weeks",
    "team_areas",
    "team_suggestions",
    "team_mix",
    "team_tools",
    "team_prs",
    "teams",
    "exec_weeks",
    "exec_periods",
    "exec_human_kinds",
    "exec_policy_events",
    "exec_agents",
    # PR analysis, code graph, renderer, and pre-push tables
    "pr_analyses",
    "pull_requests",
    "tracked_branches",
    "decisions",
    "session_signals",
    "function_reasons",
    "review_findings",
    "renders",
    "llm_calls",
    "sessions",
    "analyses",
    "pushes",
)


def upgrade() -> None:
    for table in _LEGACY_TABLES:
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
    op.execute("ALTER TABLE repos DROP COLUMN IF EXISTS pulls_etag")
    op.execute("ALTER TABLE repos DROP COLUMN IF EXISTS graph_built_sha")


def downgrade() -> None:
    # Legacy PR/graph/dashboard tables are permanently removed in favor of session-only observability.
    pass
