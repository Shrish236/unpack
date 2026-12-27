"""Checks an uploaded session and stores it with its results."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from unpack_core.ai.problems import KINDS as PROBLEM_KINDS
from unpack_core.checks import check_versions, run_checks
from unpack_core.checks.loading import loaded_at
from unpack_core.checks.skills import mcp_use
from unpack_core.guidance import DEFAULT_AGENTS, explain
from unpack_core.kiro_transcript import sanitize_for_pg
from unpack_core.schema import (
    EXT,
    FINDING_FORMAT,
    Finding,
    SessionSummary,
    UnsupportedFormat,
    check_version,
    load_session,
    problem_place,
    validation_errors,
)
from unpack_core.secrets import SecretScanner
from unpack_core.timeline import build_timeline
from unpack_core.workspace import Workspace

from ..config import settings
from ..errors import ApiError
from ..jobs.queue import enqueue
from ..models import (
    Device,
    GuidanceFile,
    Member,
    Repo,
    Session,
    SessionFinding,
    SessionRepo,
    Team,
    User,
)
from ..security import keyed_hash, new_id
from ..storage.blobs import blobs
from .scope import full_name, local, owner_of, strip


class RepoIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    owner: str = Field(min_length=1, max_length=200, pattern=r"^[\w.~-]+$")
    name: str = Field(min_length=1, max_length=200, pattern=r"^[\w. -]+$")
    default_branch: str = Field(default="main", max_length=250)
    remote_url: str | None = Field(default=None, max_length=500)


class GuidanceIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    path: str = Field(max_length=500)
    kind: Literal["steering", "skill", "repo_doc"]
    scope: str = Field(max_length=20)
    content_hash: str = Field(max_length=64)
    name: str = Field(default="", max_length=300)
    description: str | None = Field(default="", max_length=4000)
    inclusion: str | None = Field(default="", max_length=100)
    file_match_pattern: str | None = Field(default="", max_length=1000)
    text: str = Field(default="", max_length=40_000)
    first_line: int = 1
    header: str | None = Field(default="", max_length=4000)
    patterns: list[str] | None = Field(default=None, max_length=50)
    loads: Literal["always", "on_match", "on_description", "on_request", "never"] | None = None  # None: sent by an older version
    problem: str | None = Field(default="", max_length=40)
    problem_detail: str | None = Field(default="", max_length=500)
    came_later: bool | None = None
    given_by: str | None = Field(default=None, max_length=200)
    repo: str | None = Field(default=None, max_length=401)  # another one than where the work happened; `path` then begins with it
    not_opened: bool | None = None
    everywhere: bool | None = None


class CommandsIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    make: list[str] | None = Field(default=None, max_length=2000)
    scripts: list[str] | None = Field(default=None, max_length=2000)


class OtherRepoIn(RepoIn):
    opened: bool = False
    changed: int = Field(default=0, ge=0)
    commands: CommandsIn | None = None


class Upload(BaseModel):
    """The body of PUT /api/v1/sessions/{id}. It names no user or team: the token does."""

    model_config = ConfigDict(extra="ignore")
    format: int
    agent: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,30}$")
    revision: int = Field(ge=1, lt=2**62)
    repo: RepoIn
    others: list[OtherRepoIn] = Field(default_factory=list, max_length=200)
    agent_repo: str = Field(default="", max_length=401)
    capture_mode: Literal["full", "metadata"]
    finished: bool
    imported: bool = False
    ai: Literal["done", "waiting", "off"]
    session: str
    guidance: list[GuidanceIn] | None = Field(default=None, max_length=400)
    commands: CommandsIn | None = None
    findings: list[Finding] = Field(max_length=500)
    summary: SessionSummary
    versions: dict[str, Any] = Field(default_factory=dict)


def group_key(repo_id: int, f: Finding) -> str:
    """The same problem in different sessions gets the same key."""
    rule = f.data.get("rule")
    if isinstance(rule, dict) and rule.get("kind") not in (None, "", "other"):
        # By what the rule forbids, not by its wording: a fix changes the wording, and must be judged by the same problem.
        return keyed_hash(str(repo_id), f.type, f"{rule.get('path', '')}: {rule['kind']} {rule.get('value', '')}")
    return keyed_hash(str(repo_id), f.type, target_of(f))


HABITS = {
    "human_correction", "rewritten_later", "untested_edit", "ends_with_failing_tests", "outside_limits", "impossible_suggestion", "repeated_read",
    "repeated_failure", "missing_tool", "blocked_by_settings", "drift", *PROBLEM_KINDS,
}


def target_of(f: Finding) -> str:
    """What the problem is about, without details that differ from session to session."""
    rule = f.data.get("rule")
    if isinstance(rule, dict) and rule.get("text"):
        return f"{rule.get('path', '')}: {' '.join(str(rule['text']).split())}"
    if f.type == "false_claim":
        return str(f.data.get("claim", ""))
    if f.type in HABITS:
        return ""  # the habit is the problem, not the one file or command
    return " ".join(f.target.split())[:500]


def _parse(raw: bytes) -> Upload:
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ApiError(400, "invalid_json", "the upload is not valid JSON") from exc
    if isinstance(data, dict) and data.get("format") != FINDING_FORMAT:
        raise ApiError(426, "cli_too_old", "this version of Unpack is too old or too new for the server; update it")
    try:
        return Upload.model_validate(data)
    except ValueError as exc:
        first = exc.errors()[0] if hasattr(exc, "errors") else {}
        where = ".".join(str(p) for p in first.get("loc", ()))
        raise ApiError(422, "invalid_upload", f"{where}: {first.get('msg', 'not valid')}") from exc  # never the value itself


RUN_KINDS = ("person", "workflow_step", "subagent", "automated")


def _figures(up: Upload) -> dict[str, Any]:
    """What is read from the session itself, and the check that results point at real events."""
    try:
        errors = validation_errors(up.session)
        if not errors:
            load_session(up.session)
        else:
            check_version(up.session)
    except UnsupportedFormat as exc:
        raise ApiError(422, "unsupported_format", str(exc)) from exc
    except Exception as exc:
        raise ApiError(422, "invalid_session", "the session is not valid ATIF") from exc
    if errors:
        raise ApiError(422, "invalid_session", f"the session breaks the ATIF rules: {problem_place(errors[0])}")
    head: dict[str, Any] = {}
    steps: set[int] = set()
    main_id = None
    last = None
    for line in up.session.split("\n"):
        if not line.strip():
            continue
        r = json.loads(line)
        if r["type"] == "trajectory" and main_id is None:
            main_id, head = r["trajectory_id"], r["trajectory"]
        elif r["type"] == "step" and r["trajectory_id"] == main_id:
            steps.add(r["step"]["step_id"])
            last = r["step"].get("start_time") or last
    for f in up.findings:
        if not set(f.steps) <= steps:
            raise ApiError(422, "unknown_event", f"a {f.type} result points at an event that is not in the session")
    if len({f.key for f in up.findings}) != len(up.findings):
        raise ApiError(422, "duplicate_result", "two results have the same key")

    def _time(v: Any) -> datetime | None:
        try:
            t = datetime.fromisoformat(str(v))
        except ValueError:
            return None
        return t if t.tzinfo else t.replace(tzinfo=UTC)

    try:
        tl = build_timeline(up.session)
        tools, models, agents = tools_used(up.session), tl.models, [a[:200] for a in tl.agents[:20]]
    except (KeyError, TypeError, AttributeError):
        tools, models, agents = None, [], []
    others = [{"name": f"{o.owner}/{o.name}", "changed": o.changed, "opened": o.opened} for o in up.others]
    custom = any(a not in DEFAULT_AGENTS for a in agents)
    run = ((head.get("extensions") or {}).get(EXT) or {}).get("run")
    run = run if isinstance(run, dict) and run.get("kind") in RUN_KINDS else {}
    started = min(_time(head.get("start_time")) or datetime.now(UTC), datetime.now(UTC) + timedelta(minutes=5))
    return {
        "title": head.get("title"), "model": ", ".join(str(m)[:200] for m in models[:10]) or "unknown",
        "started_at": started, "ended_at": _time(head.get("end_time")) or _time(last), "tools": tools,
        "run_kind": "likely_program" if run.get("kind", "person") == "person" and up.summary.started_by == "program" else run.get("kind", "person"), "run_id": str(run["run_id"])[:200] if run.get("run_id") else None, "run": run or None,
        "places": {"agents": ["" if a in DEFAULT_AGENTS else a for a in agents] if custom else [], "agent_repo": up.agent_repo, "others": others} if custom or others else None,
    }


def tools_used(atif_text: str) -> dict[str, dict[str, int]]:
    """Connected tools (MCP) the session had, and how their calls went."""
    out: dict[str, dict[str, int]] = {}
    for line in atif_text.split("\n")[:2]:
        r = json.loads(line)
        if r["type"] == "trajectory":
            out = {str(m.get("name"))[:200]: {"calls": 0, "failed": 0} for m in (r["trajectory"].get("agent") or {}).get("mcp_servers") or []}
    for name, row in mcp_use(build_timeline(atif_text)).items():
        out[name[:200]] = {"calls": row["calls"], "failed": row["failed"]}
    return out


def guidance_used(up: Upload) -> dict[str, Any] | None:
    """Which version of each guidance file the session had, and whether the agent loaded it."""
    if up.guidance is None:
        return None
    tl = build_timeline(up.session)
    out = {}
    for g in up.guidance:
        used = loaded_at(tl, g.model_dump()) is not None
        out[g.path] = {"hash": g.content_hash, "loaded": used, "kind": g.kind, "scope": g.scope, "name": g.name,
                       "loads": g.loads, "why": explain(g.model_dump()), "given_by": g.given_by,
                       **({"repo": g.repo} if g.repo else {}), **({"not_opened": True} if g.not_opened and not used else {})}
    return out


def _scrub(up: Upload) -> Upload:
    """Second safety net. The laptop already did this with the project's own secret values."""
    scanner = SecretScanner(None, include_process_env=False)
    lines = [scanner.redact_json_line(x, {})[0] if x.strip() else x for x in up.session.split("\n")]
    if None in lines:
        raise ApiError(422, "unsupported_format", "the session is not ATIF")
    up.session = "\n".join(lines)
    up.findings = [Finding.model_validate(x) for x in scanner.redact_value([f.model_dump() for f in up.findings], {})[0]]
    up.summary = SessionSummary.model_validate(scanner.redact_value(up.summary.model_dump(), {})[0])
    if up.guidance:
        up.guidance = [GuidanceIn.model_validate(x) for x in scanner.redact_value([g.model_dump() for g in up.guidance], {})[0]]
    return up


def prepare(raw: bytes) -> tuple[Upload, dict[str, Any], dict[str, Any] | None]:
    """All the checks that need no database. Runs in a thread, because it is pure computing."""
    up = _scrub(_parse(raw))
    up.versions = sanitize_for_pg(up.versions)  # the database refuses some characters in plain columns
    return up, sanitize_for_pg(_figures(up)), sanitize_for_pg(guidance_used(up))


def _takes(team: Team, repo: RepoIn) -> bool:
    owners = {str(o).lower() for o in team.repo_owners or []}
    return not owners or repo.owner.lower() in owners


async def _team_for(db: AsyncSession, device: Device, user: User, repo: RepoIn) -> Team:
    """The machine's team if the user is still a member and the team takes this repo. Otherwise the personal space."""
    from ..deps import personal_team

    if device.team_id is not None:
        team = await db.get(Team, device.team_id)
        if team is not None and _takes(team, repo) and await db.get(Member, (team.id, user.id)) is not None:
            return team
    return await personal_team(db, user)


async def _repo(db: AsyncSession, team: Team, info: RepoIn) -> Repo:
    find = select(Repo).where(Repo.team_id == team.id, func.lower(Repo.owner) == info.owner.lower(), func.lower(Repo.name) == info.name.lower())
    repo = (await db.execute(find)).scalar_one_or_none()
    if repo is None:
        await db.execute(pg_insert(Repo).values(
            public_id=new_id(), team_id=team.id, owner=info.owner, name=info.name, default_branch=info.default_branch, remote_url=info.remote_url,
        ).on_conflict_do_nothing())
        repo = (await db.execute(find)).scalar_one()
    return repo


async def store(db: AsyncSession, device: Device, external_id: str, up: Upload, figures: dict[str, Any], used: dict[str, Any] | None) -> tuple[Session, bool]:
    """Save the newest version of a session. Returns it, and whether this upload changed anything."""
    if not re.fullmatch(r"[\w.-]{4,120}", external_id):
        raise ApiError(400, "invalid_id", "the session id is not valid")
    user = await db.get(User, device.user_id)
    assert user is not None
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"{user.id}:{up.agent}:{external_id}"})
    if up.others:  # two such uploads could each hold one repository and wait for the other
        await db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"several repositories:{device.team_id or f'user {user.id}'}"})
    row = (await db.execute(select(Session).where(
        Session.user_id == user.id, Session.agent == up.agent, Session.external_id == external_id))).scalar_one_or_none()
    if row is not None and row.revision >= up.revision:
        return row, False
    if row is not None:
        team = await db.get(Team, row.team_id)  # a session stays where it first went
        assert team is not None
        same = await db.get(Repo, row.repo_id)
        repo = same if same and (same.owner.lower(), same.name.lower()) == (up.repo.owner.lower(), up.repo.name.lower()) else await _repo(db, team, up.repo)
    else:
        team = await _team_for(db, device, user, up.repo)
        repo = await _repo(db, team, up.repo)
    before = await repos_of(db, row) if row is not None else set()
    old_blob = row.blob if row is not None else None
    blob = blobs.write(team.id, {"session": up.session, "guidance": [g.model_dump() for g in up.guidance] if up.guidance is not None else None})
    s = up.summary
    values = {
        "team_id": team.id, "repo_id": repo.id, "device_id": device.id, "revision": up.revision, "capture_mode": up.capture_mode,
        "finished": up.finished, "imported": up.imported, "ai": up.ai, "summary": s.model_dump(), "outcome": s.outcome, "credits": s.credits,
        "turns": s.turns, "corrections": s.human_corrections, "tool_calls": s.tool_calls, "failed_calls": s.failed_tool_calls,
        "guidance": used, "versions": up.versions, "blob": blob, "updated_at": datetime.now(UTC), **figures,
    }
    mine = select(Session).where(Session.user_id == user.id, Session.agent == up.agent)
    run = figures.get("run") or {}
    starter = (await db.execute(mine.where(Session.external_id == str(run["started_by"])))).scalar_one_or_none() if run.get("kind") == "subagent" and run.get("started_by") else None
    values["part_of"] = (starter.part_of or starter.id) if starter is not None and starter.external_id != external_id else None
    if row is None:
        row = Session(public_id=new_id(), user_id=user.id, agent=up.agent, external_id=external_id, **values)
        db.add(row)
    else:
        for k, v in values.items():
            setattr(row, k, v)
    if up.commands is not None and not up.imported:
        repo.commands = up.commands.model_dump()
    await db.flush()
    known = await _link(db, row, team, repo, up)
    await save_findings(db, row, up.findings)
    for g in up.guidance or []:
        its = known.get((g.repo or full_name(repo)).lower())
        if g.scope == "workspace" and up.capture_mode == "full" and its is not None:  # personal files stay with their owner
            path = strip(g.path, g.repo) if g.repo else g.path
            body = g.model_dump(exclude={"repo", "not_opened", "everywhere"}) | {"path": path}
            add = pg_insert(GuidanceFile).values(repo_id=its, path=path, content_hash=g.content_hash, body=body)
            # The same file may have been sent before by a version of Unpack that did not say how it loads.
            await db.execute(add.on_conflict_do_nothing() if g.loads is None else add.on_conflict_do_update(
                constraint="uq_guidance_version", set_={"body": add.excluded.body}))
    for s in (await db.execute(mine.where(Session.run_kind == "subagent", Session.part_of.is_(None), Session.id != row.id))).scalars().all():
        if (s.run or {}).get("started_by") == external_id:  # its subagents may have been sent first
            s.part_of = row.part_of or row.id
            before |= await repos_of(db, s)
    for r in sorted(before | await repos_of(db, row)):
        await queue_grouping(db, r)
    await db.commit()
    blobs.delete(old_blob)
    return row, True


async def _link(db: AsyncSession, row: Session, team: Team, repo: Repo, up: Upload) -> dict[str, int]:
    """Notes the other repositories of a session, in its own team: whoever may see the session's results may see theirs. One that the team
    doesn't take is only named to the session's owner. Returns those that are kept here, by name."""
    known, agent = {full_name(repo).lower(): repo.id}, up.agent_repo.lower()
    for o in up.others:
        if team.personal_user_id is None and not _takes(team, o):
            continue
        other = await _repo(db, team, o)
        known[f"{o.owner}/{o.name}".lower()] = other.id
        if o.commands is not None and not up.imported:
            other.commands = o.commands.model_dump()
    await db.execute(delete(SessionRepo).where(SessionRepo.session_id == row.id))
    links = {i: name == agent for name, i in known.items() if i != repo.id or name == agent}
    for i in sorted(links):
        await db.execute(pg_insert(SessionRepo).values(session_id=row.id, repo_id=i, agent=links[i]))
    return known


async def repos_of(db: AsyncSession, row: Session) -> set[int]:
    """All the repositories that a session counts in."""
    return {row.repo_id, *(await db.execute(select(SessionRepo.repo_id).where(SessionRepo.session_id == row.id))).scalars()}


def level_of(kind: str, severity: str, verdict: str) -> str | None:
    """How much a result says. "problem": something went wrong. "habit": small by itself, but it adds up when it happens again and again.
    "maybe": a question that no review has answered. None: it was fine, nobody can tell, or it isn't the repository's business."""
    if verdict in ("justified", "not_enough_evidence", "wrong"):
        return None
    if severity == "problem" or verdict == "real_problem":
        return "problem"
    if kind == "rule_broken" or kind.startswith("guidance_"):
        return None  # asked for by the person, or about a personal file
    return "habit" if severity == "info" else "maybe"


def counts(f: Finding) -> bool:
    """A result that says something went wrong, as far as anyone can tell."""
    return level_of(f.type, f.severity, f.verdict) == "problem"


def belongs(issue_level: str, kind: str, severity: str, verdict: str) -> bool:
    """Whether a result is one of the cases that a repeated problem of this level is made of."""
    level = level_of(kind, severity, verdict)
    return level == "problem" if issue_level == "problem" else level is not None


async def save_findings(db: AsyncSession, row: Session, findings: list[Finding]) -> None:
    """Replace a session's results. "Marked wrong" by the user survives."""
    wrong = set((await db.execute(select(SessionFinding.key).where(
        SessionFinding.session_id == row.id, SessionFinding.marked_wrong.is_(True)))).scalars())
    await db.execute(delete(SessionFinding).where(SessionFinding.session_id == row.id))
    kept = {full_name(r): r.id for r in (await db.execute(select(Repo).where(Repo.id.in_(await repos_of(db, row))))).scalars()}
    others = {str(o["name"]).lower(): None for o in (row.places or {}).get("others", [])} | {n.lower(): i for n, i in kept.items()}
    name_of = {i: n for n, i in kept.items()}
    for f in findings:
        repo_id = owner_of(f, others, row.repo_id)
        shown = local(f, name_of[repo_id]) if repo_id is not None else f
        db.add(SessionFinding(
            repo_id=repo_id,
            public_id=new_id(), session_id=row.id, key=f.key, type=f.type, severity=f.severity, confidence=f.confidence, verdict=f.verdict,
            credits=f.cost.credits, group_key=group_key(repo_id or 0, shown), body=f.model_dump(), marked_wrong=f.key in wrong,
        ))
    row.problems = sum(counts(f) and f.key not in wrong for f in findings)


async def queue_grouping(db: AsyncSession, repo_id: int) -> None:
    await enqueue(db, "group_repo", {"repo_id": repo_id}, dedupe_key=f"group:{repo_id}",
                  run_after=datetime.now(UTC) + timedelta(seconds=settings.GROUP_DELAY_SECONDS))


async def recheck(db: AsyncSession, row: Session) -> bool:
    """Run today's code checks again on a stored session. Verdicts for unchanged results are kept."""
    if row.blob is None or row.capture_mode != "full":
        return False
    data = blobs.read(row.blob)
    # File lists and make targets stay on the laptop, so checks that need them keep their old results.
    tl = build_timeline(data["session"])
    ws = Workspace(guidance=data["guidance"] or [])
    fresh, _ = run_checks(tl, ws)
    old = {f.key: f for f in (Finding.model_validate(b) for b in (await db.execute(
        select(SessionFinding.body).where(SessionFinding.session_id == row.id))).scalars())}
    merged = []
    for f in fresh:
        o = old.get(f.key)
        if o is not None and (o.verdict != "not_reviewed" or o.verdict_reason):
            f = f.model_copy(update={"verdict": o.verdict, "verdict_reason": o.verdict_reason, "cause": o.cause})
        merged.append(f)
    have = {f.key for f in merged}
    merged += [f for k, f in old.items() if k not in have and (f.confidence == "ai_review" or f.type == "impossible_suggestion")]
    await save_findings(db, row, merged)
    row.versions = {**(row.versions or {}), "checks": check_versions()}
    row.tools = tools_used(data["session"])
    for r in sorted(await repos_of(db, row)):
        await queue_grouping(db, r)
    return True


async def queue_rechecks(db: AsyncSession, limit: int = 300) -> int:
    """Stored sessions that were checked by an older version of a check, or before tools were counted, are checked again."""
    seen = Session.versions["checks"]
    older = or_(Session.tools.is_(None), *(func.coalesce(seen[name].as_integer(), 0) < version for name, version in check_versions().items()))
    ids = (await db.execute(select(Session.id).where(
        Session.blob.is_not(None), Session.capture_mode == "full", Session.finished.is_(True), older).order_by(Session.id.desc()).limit(limit))).scalars().all()
    for i in ids:
        await enqueue(db, "recheck", {"session_id": i}, dedupe_key=f"recheck:{i}", max_attempts=2)
    return len(ids)
