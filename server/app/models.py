"""Database tables. Columns of type `Private` hold text from sessions and are encrypted."""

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
from .security import Private


def _id() -> Column:
    return Column(BigInteger, primary_key=True, autoincrement=True)


def _public() -> Column:
    return Column(String(40), nullable=False, unique=True)


def _now(**kw: object) -> Column:
    return Column(DateTime(timezone=True), nullable=False, server_default=func.now(), **kw)


def _fk(target: str, *, nullable: bool = False, ondelete: str = "CASCADE", **kw: object) -> Column:
    return Column(BigInteger, ForeignKey(target, ondelete=ondelete), nullable=nullable, **kw)


# jobs


class Job(Base):
    __tablename__ = "jobs"

    id = _id()
    type = Column(Text, nullable=False)
    payload = Column(JSONB, nullable=False, default=dict)
    status = Column(Text, nullable=False, default="queued")  # queued | running | done | failed
    attempts = Column(Integer, nullable=False, default=0)
    max_attempts = Column(Integer, nullable=False, default=4)
    run_after = Column(DateTime(timezone=True), server_default=func.now())
    locked_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(Text, nullable=True)
    dedupe_key = Column(Text, unique=True, nullable=True)  # cleared when the job starts
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("ix_jobs_claim", "status", "run_after"),)


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeat"

    worker_id = Column(String(64), primary_key=True)
    beat_at = Column(DateTime(timezone=True), server_default=func.now())


class RateLimit(Base):
    """Counts of calls per key and time window."""

    __tablename__ = "rate_limits"

    key = Column(String(200), primary_key=True)
    window = Column(BigInteger, primary_key=True)
    count = Column(Integer, nullable=False, default=0)


# people and teams


class User(Base):
    __tablename__ = "users"

    id = _id()
    github_id = Column(BigInteger, unique=True, nullable=False)
    login = Column(Text, nullable=False)
    avatar_url = Column(Text, nullable=True)
    ai_enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    daily_credits = Column(Float)  # NULL: the server's DAILY_CREDITS
    metadata_only = Column(Boolean, nullable=False, default=False, server_default="false")
    excluded_repos = Column(JSONB, nullable=False, default=list, server_default="[]")
    created_at = _now()


class OAuthState(Base):
    __tablename__ = "oauth_states"

    nonce = Column(String(64), primary_key=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)


class WebSession(Base):
    __tablename__ = "web_sessions"

    id = Column(String(64), primary_key=True)  # a hash; the cookie holds the real value
    user_id = _fk("users.id")
    expires_at = Column(DateTime(timezone=True), nullable=False)


class Team(Base):
    """A space that owns repos and results. Every user has a personal one."""

    __tablename__ = "teams"

    id = _id()
    public_id = _public()
    name = Column(Text, nullable=False)
    personal_user_id = _fk("users.id", nullable=True, unique=True)
    session_days = Column(Integer, nullable=False, default=90, server_default="90")
    result_days = Column(Integer, nullable=False, default=365, server_default="365")
    repo_owners = Column(JSONB, nullable=False, default=list, server_default="[]")  # empty: every repo
    auto_update = Column(Boolean, nullable=False, default=True, server_default="true")
    created_at = _now()


class Member(Base):
    __tablename__ = "members"

    team_id = _fk("teams.id", primary_key=True)
    user_id = _fk("users.id", primary_key=True)
    role = Column(Text, nullable=False, default="member")  # admin | member
    created_at = _now()


class Invite(Base):
    __tablename__ = "invites"

    id = _id()
    public_id = _public()
    team_id = _fk("teams.id")
    code_hash = Column(String(64), nullable=False, unique=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    cancelled = Column(Boolean, nullable=False, default=False)
    uses = Column(Integer, nullable=False, default=0)
    created_at = _now()


# CLI sign-ins


class DeviceCode(Base):
    """A sign-in that waits for approval in the browser."""

    __tablename__ = "device_codes"

    device_code_hash = Column(String(64), primary_key=True)
    user_code = Column(String(12), nullable=False, unique=True)
    device_name = Column(Text, nullable=False)
    os = Column(Text, nullable=False, default="")
    invite_hash = Column(String(64), nullable=True)
    status = Column(Text, nullable=False, default="pending")  # pending | approved | denied
    user_id = _fk("users.id", nullable=True)
    team_id = _fk("teams.id", nullable=True)
    last_poll = Column(DateTime(timezone=True), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)


class Device(Base):
    __tablename__ = "devices"

    id = _id()
    public_id = _public()
    user_id = _fk("users.id", index=True)
    team_id = _fk("teams.id", nullable=True, ondelete="SET NULL")  # where its results go; none: the personal space
    name = Column(Text, nullable=False)
    os = Column(Text, nullable=False, default="")
    cli_version = Column(Text, nullable=False, default="")
    access_hash = Column(String(64), nullable=True, unique=True)
    access_expires_at = Column(DateTime(timezone=True), nullable=True)
    previous_access_hash = Column(String(64), nullable=True, index=True)  # still accepted until it would have expired
    previous_access_expires_at = Column(DateTime(timezone=True), nullable=True)
    last_seen = Column(DateTime(timezone=True), nullable=True)
    credits = Column(JSONB, nullable=True)  # what its AI has cost, by day in its own time zone. NULL: it never said
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    revoked_why = Column(Text, nullable=False, default="")
    created_at = _now()


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"

    token_hash = Column(String(64), primary_key=True)
    device_id = _fk("devices.id", index=True)
    used_at = Column(DateTime(timezone=True), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)


# sessions and results


class Repo(Base):
    """One repository inside one team. Two teams with the same repository stay apart."""

    __tablename__ = "repos"

    id = _id()
    public_id = _public()
    team_id = _fk("teams.id")
    owner = Column(Text, nullable=False)
    name = Column(Text, nullable=False)
    remote_url = Column(Text, nullable=True)
    default_branch = Column(Text, nullable=False, default="main")
    installation_id = Column(BigInteger, nullable=True)
    overview = Column(Private, nullable=True)  # what AI found across the sessions: see overview.py
    commands = Column(JSONB, nullable=True)  # make targets and package scripts; none: unknown
    created_at = _now()

    __table_args__ = (Index("uq_repo_team_name", "team_id", func.lower(owner), func.lower(name), unique=True),)


class Session(Base):
    """Figures and results of one session. The full text is a separate encrypted file (`blob`)."""

    __tablename__ = "sessions"

    id = _id()
    public_id = _public()
    user_id = _fk("users.id")
    team_id = _fk("teams.id")
    repo_id = _fk("repos.id")
    device_id = _fk("devices.id", nullable=True, ondelete="SET NULL")
    external_id = Column(Text, nullable=False)
    agent = Column(Text, nullable=False)
    revision = Column(BigInteger, nullable=False)
    capture_mode = Column(Text, nullable=False, default="full")
    finished = Column(Boolean, nullable=False, default=False)
    imported = Column(Boolean, nullable=False, default=False)
    ai = Column(Text, nullable=False, default="off")  # done | waiting | off
    model = Column(Text, nullable=False, default="unknown")
    started_at = Column(DateTime(timezone=True), nullable=False)
    ended_at = Column(DateTime(timezone=True), nullable=True)
    title = Column(Private, nullable=True)
    summary = Column(Private, nullable=False)
    outcome = Column(Text, nullable=False)
    credits = Column(Float, nullable=True)  # none: unknown
    turns = Column(Integer, nullable=False, default=0)
    corrections = Column(Integer, nullable=False, default=0)
    tool_calls = Column(Integer, nullable=False, default=0)
    failed_calls = Column(Integer, nullable=False, default=0)
    problems = Column(Integer, nullable=False, default=0)
    tools = Column(JSONB(none_as_null=True), nullable=True)  # connected tools (MCP): name -> {calls, failed}; none: not worked out
    run_kind = Column(Text, nullable=False, default="person", server_default="person")  # person | workflow_step | subagent | automated | likely_program (AI thinks so)
    run_id = Column(Text, nullable=True)  # the same for all steps of one workflow run
    run = Column(Private, nullable=True)  # names of the workflow, step and worktree; see kiro_atif._run
    part_of = _fk("sessions.id", nullable=True, index=True)  # the session whose agent started this one as its subagent, if that is stored too
    guidance = Column(JSONB(none_as_null=True), nullable=True)  # path -> {hash, loaded}; none: unknown
    places = Column(Private, nullable=True)  # {agents, agent_repo, others: [{name, changed, opened}]}: more than the repository itself; none: nothing known
    versions = Column(JSONB, nullable=False, default=dict)
    blob = Column(Text, nullable=True)  # none once the text has expired
    created_at = _now()
    updated_at = _now()  # the last upload; retention counts from here

    __table_args__ = (
        UniqueConstraint("user_id", "agent", "external_id", name="uq_session_owner"),
        Index("ix_sessions_user_started", "user_id", "started_at"),
        Index("ix_sessions_repo_started", "repo_id", "started_at"),
        Index("ix_sessions_user_run", "user_id", "run_id"),
    )


class SessionRepo(Base):
    """Another repository that a session changed or had rules from, or the one that its custom agent comes from. See analysis/scope.py."""

    __tablename__ = "session_repos"

    session_id = _fk("sessions.id", primary_key=True)
    repo_id = _fk("repos.id", primary_key=True, index=True)
    agent = Column(Boolean, nullable=False, default=False)


class SessionFinding(Base):
    __tablename__ = "findings"

    id = _id()
    public_id = _public()
    session_id = _fk("sessions.id", index=True)
    repo_id = _fk("repos.id", nullable=True, ondelete="SET NULL", index=True)  # the one that can solve it; none: not kept here
    key = Column(String(16), nullable=False)
    type = Column(Text, nullable=False)
    severity = Column(Text, nullable=False)
    confidence = Column(Text, nullable=False)
    verdict = Column(Text, nullable=False)
    credits = Column(Float, nullable=True)
    group_key = Column(String(32), nullable=False)
    body = Column(Private, nullable=False)  # the whole Finding
    marked_wrong = Column(Boolean, nullable=False, default=False, server_default="false")

    __table_args__ = (UniqueConstraint("session_id", "key", name="uq_finding_key"), Index("ix_findings_group", "group_key"))


class GuidanceFile(Base):
    """Every version of a steering or skill file that was seen in a repo."""

    __tablename__ = "guidance_files"

    id = _id()
    repo_id = _fk("repos.id")
    path = Column(Text, nullable=False)
    content_hash = Column(String(64), nullable=False)
    body = Column(Private, nullable=False)
    seen_at = _now()

    __table_args__ = (UniqueConstraint("repo_id", "path", "content_hash", name="uq_guidance_version"),)


# repeated problems, fixes and their effect


class Issue(Base):
    __tablename__ = "issues"

    id = _id()
    public_id = _public()
    repo_id = _fk("repos.id")
    group_key = Column(String(32), nullable=False)
    type = Column(Text, nullable=False)
    title = Column(Private, nullable=False)
    target = Column(Private, nullable=False)
    status = Column(Text, nullable=False, default="open")  # open | ignored | wrong | fixed | gone
    ignored_until_sessions = Column(Integer, nullable=True)  # an ignored issue comes back above this count
    sessions = Column(Integer, nullable=False, default=0)
    people = Column(Integer, nullable=False, default=0)
    level = Column(Text, nullable=False, default="problem", server_default="problem")  # problem | habit | maybe
    detail = Column(Private, nullable=True)  # what it is made of: see group.py
    under = Column(Private, nullable=True)  # what its cases have in common: see underneath.py
    credits = Column(Float, nullable=True)
    first_seen = Column(DateTime(timezone=True), nullable=False)
    last_seen = Column(DateTime(timezone=True), nullable=False)
    created_at = _now()
    updated_at = _now(onupdate=func.now())

    __table_args__ = (UniqueConstraint("repo_id", "group_key", name="uq_issue_group"),)


class Fix(Base):
    """One suggested change to one guidance file."""

    __tablename__ = "fixes"

    id = _id()
    public_id = _public()
    issue_id = _fk("issues.id", index=True)
    kind = Column(Text, nullable=False)  # edit_rule | edit_skill | make_it_load | none
    path = Column(Text, nullable=False, default="")
    base_hash = Column(String(64), nullable=False, default="")  # version of the file it was written for; "": a new file
    body = Column(Private, nullable=False)  # {before, after, why}
    created_at = _now()


class PullRequest(Base):
    __tablename__ = "pull_requests"

    id = _id()
    public_id = _public()
    issue_id = _fk("issues.id")
    fix_id = _fk("fixes.id", unique=True)  # one fix, one pull request
    opened_by = _fk("users.id", nullable=True, ondelete="SET NULL")
    number = Column(Integer, nullable=True)
    url = Column(Text, nullable=False, default="")
    branch = Column(Text, nullable=False)
    path = Column(Text, nullable=False)
    new_hash = Column(String(64), nullable=False)  # the file version that sessions "after" have
    state = Column(Text, nullable=False, default="opening")  # opening | open | merged | closed
    merged_at = Column(DateTime(timezone=True), nullable=True)
    created_at = _now()


class ServerSetting(Base):
    """What the server's owner set up on the website, such as the GitHub App with its keys. Encrypted."""

    __tablename__ = "server_settings"

    key = Column(Text, primary_key=True)
    value = Column(Private, nullable=False)


class AISpend(Base):
    """What the server's own AI cost, per team and month."""

    __tablename__ = "ai_spend"

    team_id = _fk("teams.id", primary_key=True)
    month = Column(String(7), primary_key=True)
    usd = Column(Float, nullable=False, default=0.0)


class AuditLog(Base):
    """Who looked at or deleted what. Kept when the thing itself is gone, and holds no session text."""

    __tablename__ = "audit_log"

    id = _id()
    at = _now()
    user_id = Column(BigInteger, nullable=True)
    team_id = Column(BigInteger, nullable=True)
    action = Column(Text, nullable=False)
    target = Column(Text, nullable=False, default="")

    __table_args__ = (Index("ix_audit_team_at", "team_id", "at"),)
