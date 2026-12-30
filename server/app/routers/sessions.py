"""The website's own-data pages: my sessions, one session, and settings."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from unpack_core.checks import RELEASED
from unpack_core.checks.skills import skill_use
from unpack_core.guidance import DEFAULT_AGENTS
from unpack_core.schema import found_by
from unpack_core.timeline import Event, build_timeline
from unpack_core.workspace import Workspace

from ..analysis.ingest import counts, level_of, queue_grouping
from ..analysis.retention import delete_sessions, delete_team
from ..analysis.scope import about
from ..config import settings
from ..db import DB
from ..deps import audit, not_found, own_session, personal_team, signed_in
from ..errors import ApiError
from ..models import (
    Device,
    Fix,
    Issue,
    Member,
    Repo,
    Session,
    SessionFinding,
    SessionRepo,
    Team,
    User,
)
from ..storage.blobs import blobs

router = APIRouter()
MAX_OUTPUT = 4000


@router.get("/api/me")
async def me(user: User = Depends(signed_in), db: AsyncSession = DB) -> dict[str, Any]:
    await personal_team(db, user)
    teams = (await db.execute(select(Team, Member.role).join(Member, Member.team_id == Team.id).where(Member.user_id == user.id)
                              .order_by(Team.personal_user_id.is_(None), Team.name))).all()
    devices = (await db.execute(select(func.count()).select_from(Device).where(Device.user_id == user.id, Device.revoked_at.is_(None)))).scalar_one()
    return {
        "login": user.login, "avatar_url": user.avatar_url, "devices": devices, "server": settings.UNPACK_BASE_URL.rstrip("/"),
        "settings": {k: getattr(user, k) for k in ("ai_enabled", "metadata_only", "excluded_repos")}
        | {"daily_credits": settings.DAILY_CREDITS if user.daily_credits is None else user.daily_credits},
        "teams": [{"id": t.public_id, "name": t.name, "personal": t.personal_user_id is not None, "role": role} for t, role in teams],
    }


class SettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ai_enabled: bool | None = None
    daily_credits: float | None = Field(default=None, ge=0, le=1000)
    metadata_only: bool | None = None
    excluded_repos: list[str] | None = Field(default=None, max_length=200)


@router.patch("/api/me/settings")
async def change_settings(body: SettingsIn, user: User = Depends(signed_in)) -> dict[str, bool]:
    for k, v in body.model_dump(exclude_none=True).items():
        setattr(user, k, sorted({r.strip()[:300] for r in v if r.strip()}) if k == "excluded_repos" else v)
    return {"ok": True}


@router.delete("/api/me", status_code=204)
async def delete_me(confirm: str = Query(), user: User = Depends(signed_in), db: AsyncSession = DB) -> None:
    """The account, every session of this person in every team, and their machines."""
    if confirm != user.login:
        raise ApiError(400, "not_confirmed", "type your user name to confirm")
    left: list[Team] = []
    for team in (await db.execute(select(Team).join(Member, Member.team_id == Team.id).where(
            Member.user_id == user.id, Team.personal_user_id.is_(None)))).scalars():
        others = (await db.execute(select(Member).where(Member.team_id == team.id, Member.user_id != user.id))).scalars().all()
        if not others:
            left.append(team)
        elif not any(m.role == "admin" for m in others):
            raise ApiError(409, "last_admin", f"make someone else an admin of {team.name} first")
    await delete_sessions(db, Session.user_id == user.id)
    for team in [*left, await personal_team(db, user)]:
        await delete_team(db, team)
    audit(db, "account_deleted", target=str(user.id))
    await db.delete(user)


def _agent(s: Session) -> dict[str, Any] | None:
    """The custom agent of a session and the repository it comes from, if it had one."""
    names = [a for a in (s.places or {}).get("agents", []) if a]
    return {"name": ", ".join(names), "repo": s.places.get("agent_repo", "")} if names else None


def _title(s: Session) -> str:
    return str(s.title or s.summary.get("goal") or "Untitled session")


def _row(s: Session, repo: Repo, team: Team) -> dict[str, Any]:
    return {
        "id": s.public_id, "title": _title(s), "agent": s.agent, "model": s.model,
        "repo": {"id": repo.public_id, "name": f"{repo.owner}/{repo.name}"}, "team": {"id": team.public_id, "name": team.name},
        "custom_agent": _agent(s),
        "started_at": s.started_at, "outcome": s.outcome, "credits": s.credits, "turns": s.turns, "problems": s.problems,
        "run": {"kind": s.run_kind} | {k: str((s.run or {}).get(k) or "") for k in ("workflow", "step", "worktree", "tool")}
        | {k: (s.run or {}).get(k) for k in ("same_instructions", "right_after", "at_once")},
        "finished": s.finished, "imported": s.imported, "ai": s.ai, "capture_mode": s.capture_mode,
    }


@router.get("/api/sessions")
async def sessions(
    repo: str | None = None, outcome: Literal["verified", "likely_done", "not_done", "unknown"] | None = None,
    after: datetime | None = None, before: datetime | None = None, problems: bool = False,
    started_by: Literal["person", "program"] | None = None, limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(signed_in), db: AsyncSession = DB,
) -> dict[str, Any]:
    q = select(Session, Repo, Team).join(Repo, Repo.id == Session.repo_id).join(Team, Team.id == Session.team_id).where(
        Session.user_id == user.id, Session.part_of.is_(None))  # a subagent is shown inside its session

    def _or_a_subagent(fits: ColumnElement[bool]) -> ColumnElement[bool]:
        return or_(fits, Session.id.in_(select(Session.part_of).where(Session.user_id == user.id, Session.part_of.is_not(None), fits).correlate(None)))

    if repo:
        wanted = (await db.execute(select(Repo.id).where(Repo.public_id == repo))).scalar_one_or_none()
        q = q.where(_or_a_subagent(about(wanted or 0)))
    if outcome:
        q = q.where(Session.outcome == outcome)
    if after:
        q = q.where(Session.started_at >= after)
    if before:
        q = q.where(Session.started_at < before)
    if started_by:
        q = q.where((Session.run_kind == "person") if started_by == "person" else (Session.run_kind != "person"))
    if problems:
        q = q.where(_or_a_subagent(Session.problems > 0))
    rows = (await db.execute(q.order_by(Session.started_at.desc(), Session.id.desc()).limit(limit + 1))).all()
    kids = {r.part_of: r for r in await db.execute(select(Session.part_of, func.count().label("n"), func.sum(Session.problems).label("problems")).where(
        Session.part_of.in_([r[0].id for r in rows])).group_by(Session.part_of))}
    repos = (await db.execute(select(Repo).where(
        Repo.id.in_(select(Session.repo_id).where(Session.user_id == user.id))
        | Repo.id.in_(select(SessionRepo.repo_id).join(Session, Session.id == SessionRepo.session_id).where(Session.user_id == user.id, SessionRepo.agent.is_(True)))
    ).order_by(Repo.owner, Repo.name))).scalars()
    return {
        "sessions": [_row(*r) | ({"subagent_count": k.n, "problems": r[0].problems + int(k.problems)} if (k := kids.get(r[0].id)) else {"subagent_count": 0})
                     for r in rows[:limit]], "more": len(rows) > limit,
        "repos": [{"id": r.public_id, "name": f"{r.owner}/{r.name}"} for r in repos],
    }


async def same_run(db: AsyncSession, row: Session) -> dict[str, Any]:
    """The session that started this one, and the steps of its workflow runs."""
    run = row.run or {}
    ids = [str(w.get("run_id")) for w in run.get("started") or []] + ([row.run_id] if row.run_id else [])
    mine = select(Session).where(Session.user_id == row.user_id, Session.agent == row.agent)

    def _short(s: Session) -> dict[str, Any]:
        return {"id": s.public_id, "title": _title(s), "step": str((s.run or {}).get("step") or ""),
                "outcome": s.outcome, "credits": s.credits, "problems": s.problems}

    steps = (await db.execute(mine.where(Session.run_id.in_(ids)).order_by(Session.started_at, Session.id).limit(100))).scalars().all() if ids else []
    parent = (await db.execute(mine.where(Session.external_id == str(run["started_by"])))).scalar_one_or_none() if run.get("started_by") else None
    return {"parent": _short(parent) if parent else None, "steps": [_short(s) for s in steps]}


async def repeated(db: AsyncSession, findings: Sequence[SessionFinding]) -> dict[str, dict[str, Any]]:
    """The repeated problems of their repositories that these findings are cases of, by their group."""
    rows = (await db.execute(select(Issue).where(Issue.repo_id.in_({f.repo_id for f in findings}), Issue.status == "open", Issue.group_key.in_({f.group_key for f in findings})))).scalars().all()
    fixes = set((await db.execute(select(Fix.issue_id).where(Fix.issue_id.in_([i.id for i in rows]), Fix.kind != "none"))).scalars())
    return {i.group_key: {"id": i.public_id, "sessions": i.sessions, "has_fix": i.id in fixes} for i in rows}


async def _places(db: AsyncSession, row: Session) -> list[dict[str, Any]]:
    """The other repositories of a session: how many files were changed in each, and a link if the team keeps it."""
    ids = {f"{r.owner}/{r.name}".lower(): r.public_id for r in (await db.execute(
        select(Repo).join(SessionRepo, SessionRepo.repo_id == Repo.id).where(SessionRepo.session_id == row.id))).scalars()}
    places = row.places or {}
    home = str(places.get("agent_repo") or "").lower()
    return [o | {"id": ids.get(o["name"].lower()), "agent": o["name"].lower() == home} for o in places.get("others", [])]


def finding_json(r: SessionFinding, known: dict[str, dict[str, Any]], of: dict[str, Any] | None = None) -> dict[str, Any]:
    b = r.body
    counted = level_of(r.type, r.severity, r.verdict) == "problem" and not r.marked_wrong
    return {
        "id": r.public_id, "type": b["type"], "title": b["title"], "detail": b["detail"], "steps": b["steps"], "turn": b["turn"],
        "severity": b["severity"], "confidence": b["confidence"], "verdict": b["verdict"], "verdict_reason": b["verdict_reason"],
        "cause": b["cause"], "of": of, "not_opened": b["data"].get("loaded") == "not_opened", "cost": b["cost"], "marked_wrong": r.marked_wrong, "experimental": b["check"] not in RELEASED,
        "found_by": found_by(b["type"], b["confidence"], b["check"]), "judged_by": "tier1" if b["confidence"] == "measured" and b["verdict"] != "not_reviewed" else None,
        "counts": counted, "repeated": known.get(r.group_key) if counted else None,
    }


def _cut(text: str, limit: int = MAX_OUTPUT) -> str:
    return text if len(text) <= limit else f"{text[: limit * 3 // 4]}\n[… {len(text) - limit} characters not shown …]\n{text[-limit // 4 :]}"


def _events(events: list[Event]) -> list[dict[str, Any]]:
    return [{
        "step": e.step, "turn": e.turn, "kind": e.kind, "name": e.name, "text": _cut(e.text), "command": _cut(e.command, 4000), "path": e.path,
        "output": _cut(e.output), "note": e.note, "paths": e.ext.get("paths", [])[:20], "test": e.is_test, "tried": e.tries_out, "by_program": e.by_program, "time": e.time,
        "state": "denied" if e.denied else "unfinished" if not e.finished else "failed" if e.failed else "ok",
        "changes": [{"path": c.path, "old": _cut(c.old or "", 1500), "new": _cut(c.new or "", 1500), "deleted": c.deleted} for c in e.changes[:20]],
    } for e in events]


async def _subagents(db: AsyncSession, row: Session, seen: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Who the agent sent off, in the order of their start. Kiro keeps the log of some inside the session. Others got a session of their own,
    which is reviewed like any other and has its own page."""
    own = {s.external_id: s for s in (await db.execute(select(Session).where(Session.part_of == row.id).order_by(Session.started_at, Session.id).limit(200))).scalars()}
    problems: dict[int, list[str]] = {}
    for f in (await db.execute(select(SessionFinding).where(SessionFinding.session_id.in_([s.id for s in own.values()]), SessionFinding.marked_wrong.is_(False))
                               .order_by(SessionFinding.id))).scalars():
        if level_of(f.type, f.severity, f.verdict) == "problem":
            problems.setdefault(f.session_id, []).append(f.body["title"])
    known = {s["id"]: s for s in seen}
    out = []
    for i in dict.fromkeys([*known, *own]):
        s, k = own.get(i), known.get(i, {})
        out.append({
            "id": s.public_id if s else None, "name": k.get("name") or str(((s.run or {}) if s else {}).get("step") or "subagent"),
            "task": k.get("task") or (str(s.summary.get("goal") or "") if s else ""), "result": k.get("result") or "", "went_well": k.get("went_well"),
            "files": k.get("files") or (s.summary.get("files_changed", [])[:50] if s else []), "credits": s.credits if s else None, "outcome": s.outcome if s else None,
            "problems": s.problems if s else 0, "titles": list(dict.fromkeys(problems.get(s.id, [])))[:5] if s else [],
            "events": [] if s else k.get("events", []),
        })
    return out


def timeline_json(atif_text: str, guidance: list[dict[str, Any]] | None) -> dict[str, Any]:
    """What the session page shows of the full text: every event, how skills were used, and where the work began."""
    tl = build_timeline(atif_text)
    skills = [{"name": s["name"], "state": s["state"], "step": s["loaded_at_step"], "missing": s.get("missing", [])[:10], "why": s["why"]}
              for s in skill_use(tl, Workspace(guidance=guidance or []))]
    head = json.loads(atif_text.split("\n", 2)[1]).get("trajectory") or {}
    vcs = ((head.get("environments") or [{}])[0] or {}).get("vcs") or {}
    subagents = [{"id": s["id"], "name": s["name"], "task": _cut(s.get("task", "")), "result": _cut(s.get("result", "")), "went_well": s.get("went_well"),
                  "files": sorted(set(s["edits"]))[:50], "events": _events(tl.subagent_events[s["id"]][:300])} for s in tl.subagents[:200]]
    return {"events": _events(tl.events), "subagents": subagents, "turns": tl.turns, "skills": skills, "agents": ["" if a in DEFAULT_AGENTS else a for a in tl.agents], "start": {"branch": vcs.get("branch"), "commit": vcs.get("commit")}}


@router.get("/api/sessions/{session_id}")
async def one_session(row: Session = Depends(own_session), user: User = Depends(signed_in), db: AsyncSession = DB) -> dict[str, Any]:
    """Only the owner gets here."""
    repo, team = await db.get(Repo, row.repo_id), await db.get(Team, row.team_id)
    assert repo and team
    findings = (await db.execute(select(SessionFinding).where(SessionFinding.session_id == row.id).order_by(SessionFinding.id))).scalars().all()
    known = await repeated(db, findings) if findings else {}
    owners = {r.id: {"id": r.public_id, "name": f"{r.owner}/{r.name}"} for r in (await db.execute(
        select(Repo).where(Repo.id.in_({f.repo_id for f in findings} - {row.repo_id, None})))).scalars()}
    unneeded = {f.body["data"].get("file") for f in findings if f.type == "loaded_unneeded" and not f.marked_wrong}
    out = _row(row, repo, team) | {
        "other_repos": await _places(db, row),
        "ended_at": row.ended_at, "summary": row.summary, "corrections": row.corrections, "tool_calls": row.tool_calls,
        "failed_calls": row.failed_calls, "versions": row.versions, "findings": [finding_json(f, known, owners.get(f.repo_id)) for f in findings],
        "guidance": [{"path": p, **g, **({"unneeded": True} if p in unneeded else {})} for p, g in (row.guidance or {}).items()] if row.guidance is not None else None,
        "same_run": await same_run(db, row),
        "tools": [{"name": n, **t} for n, t in sorted((row.tools or {}).items())], "timeline": None, "text_expires": row.updated_at + timedelta(days=team.session_days),
    }
    audit(db, "session_viewed", user=user, team_id=row.team_id, target=row.public_id)
    if row.blob:
        try:
            data = await asyncio.to_thread(blobs.read, row.blob)
        except FileNotFoundError:
            data = None
        if data:
            out["timeline"] = await asyncio.to_thread(timeline_json, data["session"], data.get("guidance"))
    out["subagents"] = await _subagents(db, row, out["timeline"].pop("subagents") if out["timeline"] else [])
    return out


@router.delete("/api/sessions/{session_id}", status_code=204)
async def delete_session(row: Session = Depends(own_session), user: User = Depends(signed_in), db: AsyncSession = DB) -> None:
    audit(db, "session_deleted", user=user, team_id=row.team_id, target=row.public_id)
    await delete_sessions(db, Session.id == row.id)


class Mark(BaseModel):
    model_config = ConfigDict(extra="forbid")
    wrong: bool


@router.patch("/api/sessions/{session_id}/findings/{finding_id}")
async def mark(finding_id: str, body: Mark, row: Session = Depends(own_session), db: AsyncSession = DB) -> dict[str, bool]:
    """The user says a result is wrong. It no longer counts anywhere."""
    f = (await db.execute(select(SessionFinding).where(SessionFinding.public_id == finding_id, SessionFinding.session_id == row.id))).scalar_one_or_none()
    if f is None:
        raise not_found()
    f.marked_wrong = body.wrong
    await db.flush()
    rest = (await db.execute(select(SessionFinding).where(SessionFinding.session_id == row.id))).scalars().all()
    from unpack_core.schema import Finding

    row.problems = sum(counts(Finding.model_validate(x.body)) and not x.marked_wrong for x in rest)
    await queue_grouping(db, f.repo_id or row.repo_id)
    return {"ok": True}


@router.get("/api/me/export")
async def export(user: User = Depends(signed_in), db: AsyncSession = DB) -> dict[str, Any]:
    """Everything stored about this person's sessions, without the full texts."""
    rows = (await db.execute(select(Session, Repo, Team).join(Repo, Repo.id == Session.repo_id).join(Team, Team.id == Session.team_id)
                             .where(Session.user_id == user.id).order_by(Session.started_at))).all()
    found: dict[int, list[dict[str, Any]]] = {}
    for f in (await db.execute(select(SessionFinding).join(Session, Session.id == SessionFinding.session_id).where(Session.user_id == user.id).order_by(SessionFinding.id))).scalars():
        found.setdefault(f.session_id, []).append(f.body | {"marked_wrong": f.marked_wrong})
    return json.loads(json.dumps({"login": user.login, "sessions": [
        _row(*r) | {"summary": r[0].summary, "guidance": r[0].guidance, "tools": r[0].tools, "findings": found.get(r[0].id, [])} for r in rows]}, default=str))
