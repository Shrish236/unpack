"""SQLAlchemy ORM models for Unpack session observability, 3-tier analysis, and auth."""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB

from .db import Base


class Repo(Base):
    __tablename__ = "repos"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    owner = Column(Text, nullable=False)
    name = Column(Text, nullable=False)
    remote_url = Column(Text, nullable=True)
    default_branch = Column(Text, nullable=False, default="main")
    installation_id = Column(BigInteger, nullable=True)
    ingest_token_hash = Column(String(64), nullable=True, unique=True)
    status = Column(Text, nullable=False, default="active")  # active | disabled
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (UniqueConstraint("owner", "name", name="uq_repo_owner_name"),)


class Job(Base):
    __tablename__ = "jobs"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    type = Column(Text, nullable=False)  # analyze_turn | collate_session | synthesize_repo
    payload = Column(JSONB, nullable=False, default=dict)
    status = Column(Text, nullable=False, default="queued")  # queued | running | done | failed
    attempts = Column(Integer, nullable=False, default=0)
    max_attempts = Column(Integer, nullable=False, default=4)
    run_after = Column(DateTime(timezone=True), server_default=func.now())
    locked_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(Text, nullable=True)
    dedupe_key = Column(Text, unique=True, nullable=True)  # cleared when the job finishes
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("ix_jobs_claim", "status", "run_after"),)  # queue claim


class OAuthState(Base):
    """Login states issued by /auth/login. Each state is accepted once."""

    __tablename__ = "oauth_states"

    nonce = Column(String(64), primary_key=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)


class User(Base):
    __tablename__ = "users"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    github_id = Column(BigInteger, unique=True, nullable=False)
    login = Column(Text, nullable=False)
    avatar_url = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class WebSession(Base):
    __tablename__ = "web_sessions"

    id = Column(String(64), primary_key=True)
    user_id = Column(BigInteger, ForeignKey("users.id"), nullable=False)
    oauth_token_encrypted = Column(Text, nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)


class AccessCache(Base):
    __tablename__ = "access_cache"

    user_id = Column(BigInteger, ForeignKey("users.id"), primary_key=True)
    repo_id = Column(BigInteger, ForeignKey("repos.id"), primary_key=True)
    allowed = Column(Boolean, nullable=False)
    checked_at = Column(DateTime(timezone=True), server_default=func.now())


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeat"

    worker_id = Column(String(64), primary_key=True)
    beat_at = Column(DateTime(timezone=True), server_default=func.now())


class AgentSession(Base):
    """One agent conversation session captured turn-by-turn (Kiro V3 first)."""

    __tablename__ = "agent_sessions"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    repo_id = Column(BigInteger, ForeignKey("repos.id"), nullable=False)
    external_session_id = Column(Text, nullable=False)
    agent = Column(Text, nullable=False, default="kiro-v3")
    title = Column(Text, nullable=False, default="")
    model_id = Column(Text, nullable=False, default="")
    agent_mode = Column(Text, nullable=False, default="")
    capture_mode = Column(Text, nullable=False, default="full")  # full | metadata
    workspace_paths = Column(JSONB, nullable=False, default=list, server_default="[]")
    workspace_snapshot = Column(JSONB, nullable=True)
    running_state = Column(JSONB, nullable=False, default=dict, server_default="{}")
    state = Column(Text, nullable=False, default="provisional")  # provisional | final
    started_at = Column(DateTime(timezone=True), nullable=True)
    last_activity_at = Column(DateTime(timezone=True), server_default=func.now())
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("repo_id", "external_session_id", name="uq_agent_session_repo_ext"),
        Index("ix_agent_sessions_repo_activity", "repo_id", "last_activity_at"),
    )


class Turn(Base):
    """One completed prompt-to-response turn inside an AgentSession."""

    __tablename__ = "turns"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    session_id = Column(BigInteger, ForeignKey("agent_sessions.id", ondelete="CASCADE"), nullable=False)
    repo_id = Column(BigInteger, ForeignKey("repos.id"), nullable=False)
    turn_index = Column(Integer, nullable=False)
    execution_id = Column(Text, nullable=False, default="")
    prompt = Column(Text, nullable=False, default="")
    stop_reason = Column(Text, nullable=False, default="")
    credits = Column(Float, nullable=True)
    duration_ms = Column(Integer, nullable=True)
    tool_calls_count = Column(Integer, nullable=False, default=0)
    failed_tool_calls = Column(Integer, nullable=False, default=0)
    steering_loaded = Column(JSONB, nullable=False, default=list, server_default="[]")
    parsed = Column(JSONB, nullable=False, default=dict, server_default="{}")
    tier0_signals = Column(JSONB, nullable=False, default=dict, server_default="{}")
    transcript_uri = Column(Text, nullable=True)
    status = Column(Text, nullable=False, default="queued")  # queued | running | done | failed
    analysis_error = Column(Text, nullable=True)
    analysis_model = Column(Text, nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    ended_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("session_id", "turn_index", name="uq_turn_session_index"),
        Index("ix_turns_repo_created", "repo_id", "created_at"),
    )


class TurnFinding(Base):
    """One behaviour, skill, tool, context, or friction finding extracted from a single turn."""

    __tablename__ = "turn_findings"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    repo_id = Column(BigInteger, ForeignKey("repos.id"), nullable=False)
    session_id = Column(BigInteger, ForeignKey("agent_sessions.id", ondelete="CASCADE"), nullable=False)
    turn_id = Column(BigInteger, ForeignKey("turns.id", ondelete="CASCADE"), nullable=False)
    kind = Column(Text, nullable=False)  # behaviour | skill | tool | context | friction
    type = Column(Text, nullable=False)
    statement = Column(Text, nullable=False, default="")
    entity_key = Column(Text, nullable=True)
    rule_ref = Column(Text, nullable=True)
    quote = Column(Text, nullable=False, default="")
    evidence = Column(JSONB, nullable=False, default=dict, server_default="{}")
    cost_credits = Column(Float, nullable=False, default=0.0)
    cost_ms = Column(Integer, nullable=False, default=0)
    source = Column(Text, nullable=False, default="tier0")  # tier0 | llm
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("ix_turn_findings_repo_kind", "repo_id", "kind"),
        Index("ix_turn_findings_turn", "turn_id"),
    )


class RepoSuggestion(Base):
    """Actionable Tier 3 repo improvement derived from cross-session synthesis."""

    __tablename__ = "repo_suggestions"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    repo_id = Column(BigInteger, ForeignKey("repos.id"), nullable=False)
    fingerprint = Column(Text, nullable=False)
    kind = Column(Text, nullable=False)  # steering | skill | mcp_or_tool | repo_doc | workflow | friction
    action = Column(Text, nullable=False, default="edit_existing", server_default="edit_existing")  # edit_existing | prune_or_scope | create_new
    priority = Column(Text, nullable=False, default="must_do", server_default="must_do")  # must_do | recommended
    title = Column(Text, nullable=False)
    statement = Column(Text, nullable=False)
    target_path = Column(Text, nullable=True)
    draft_content = Column(Text, nullable=False, default="")
    entity_key = Column(Text, nullable=True)
    session_count = Column(Integer, nullable=False, default=1)
    occurrence_count = Column(Integer, nullable=False, default=1)
    total_credits = Column(Float, nullable=False, default=0.0)
    total_duration_ms = Column(Integer, nullable=False, default=0)
    evidence = Column(JSONB, nullable=False, default=list, server_default="[]")
    status = Column(Text, nullable=False, default="open")  # open | accepted | dismissed
    first_seen_at = Column(DateTime(timezone=True), server_default=func.now())
    last_seen_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("repo_id", "fingerprint", name="uq_repo_suggestion_fp"),
        Index("ix_repo_suggestions_repo_status", "repo_id", "status"),
    )


class RepoInsight(Base):
    """Tier 3 cross-session repository synthesis report produced by a single headless LLM pass."""

    __tablename__ = "repo_insights"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    repo_id = Column(BigInteger, ForeignKey("repos.id"), nullable=False)
    window_sessions = Column(Integer, nullable=False, default=30)
    analyzed_sessions_count = Column(Integer, nullable=False, default=0)
    analyzed_turns_count = Column(Integer, nullable=False, default=0)
    total_credits = Column(Float, nullable=False, default=0.0)
    model_id = Column(Text, nullable=True)
    executive_summary = Column(Text, nullable=False, default="")
    pain_points = Column(JSONB, nullable=False, default=list, server_default="[]")
    context_health = Column(JSONB, nullable=False, default=dict, server_default="{}")
    status = Column(Text, nullable=False, default="done")  # done | failed
    error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("ix_repo_insights_repo_created", "repo_id", "created_at"),
    )


class SessionInsight(Base):
    """Tier 2 holistic single-session audit across all turns of one AgentSession."""

    __tablename__ = "session_insights"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    repo_id = Column(BigInteger, ForeignKey("repos.id"), nullable=False)
    session_id = Column(BigInteger, ForeignKey("agent_sessions.id", ondelete="CASCADE"), nullable=False, unique=True)
    turns_analyzed = Column(Integer, nullable=False, default=0)
    human_interventions = Column(Integer, nullable=False, default=0)
    total_credits = Column(Float, nullable=False, default=0.0)
    peak_context_pct = Column(Float, nullable=True)
    outcome = Column(Text, nullable=False, default="unknown")  # smooth | course_corrected | struggled | looped | diverted | unknown
    initial_goal = Column(Text, nullable=False, default="", server_default="")
    final_outcome_achieved = Column(Text, nullable=False, default="", server_default="")
    goal_deviation_summary = Column(Text, nullable=False, default="", server_default="")
    session_summary = Column(Text, nullable=False, default="")
    path_assessment = Column(Text, nullable=False, default="")
    confusion_and_loops = Column(JSONB, nullable=False, default=list, server_default="[]")
    human_guidance_summary = Column(Text, nullable=False, default="")
    efficiency_audit = Column(JSONB, nullable=False, default=dict, server_default="{}")
    skills_assessment = Column(JSONB, nullable=False, default=dict, server_default="{}")
    steering_assessment = Column(JSONB, nullable=False, default=dict, server_default="{}")
    context_verdict = Column(JSONB, nullable=False, default=dict, server_default="{}")
    collated_findings = Column(JSONB, nullable=False, default=list, server_default="[]")
    session_recommendations = Column(JSONB, nullable=False, default=list, server_default="[]")
    model_id = Column(Text, nullable=True)
    status = Column(Text, nullable=False, default="done")  # done | failed
    error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("ix_session_insights_repo_updated", "repo_id", "updated_at"),
    )


class AnalysisLLMRun(Base):
    """Universal harness- and model-agnostic cost/usage ledger for Unpack's own analysis calls."""

    __tablename__ = "analysis_llm_runs"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    scope = Column(Text, nullable=False)  # turn | session | repo
    purpose = Column(Text, nullable=False)  # kiro_turn | session_collate | repo_synthesis | json_repair
    repo_id = Column(BigInteger, ForeignKey("repos.id"), nullable=True)
    session_id = Column(BigInteger, ForeignKey("agent_sessions.id", ondelete="SET NULL"), nullable=True)
    turn_id = Column(BigInteger, ForeignKey("turns.id", ondelete="SET NULL"), nullable=True)
    backend = Column(Text, nullable=False, default="kiro")  # kiro | claude_code | gemini | anthropic | openai | ...
    execution_mode = Column(Text, nullable=False, default="harness_cli")  # harness_cli | api
    model = Column(Text, nullable=False, default="")
    effort = Column(Text, nullable=True)
    prompt_version = Column(Integer, nullable=False, default=1)
    attempt = Column(Integer, nullable=False, default=1)
    billing_unit = Column(Text, nullable=False, default="credit")  # credit | usd | tokens
    credits_used = Column(Float, nullable=True)
    input_tokens = Column(Integer, nullable=True)
    output_tokens = Column(Integer, nullable=True)
    thinking_tokens = Column(Integer, nullable=True)
    cached_tokens = Column(Integer, nullable=True)
    estimated_cost_usd = Column(Float, nullable=True)
    mcp_tool_calls = Column(Integer, nullable=False, default=0)
    latency_ms = Column(Integer, nullable=False, default=0)
    status = Column(Text, nullable=False, default="ok")  # ok | error | quota | timeout
    error = Column(Text, nullable=True)
    external_run_id = Column(Text, nullable=True)
    request_hash = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("ix_analysis_llm_runs_repo_created", "repo_id", "created_at"),
        Index("ix_analysis_llm_runs_scope_created", "scope", "created_at"),
        Index("ix_analysis_llm_runs_session", "session_id"),
    )
