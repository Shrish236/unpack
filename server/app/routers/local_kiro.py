"""Read and status-update endpoints for local Kiro V3 session usage and suggestions."""

from __future__ import annotations

import hmac
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import delete, desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from unpack_core.kiro_transcript import extract_tier0_signals, parse_kiro_session, sanitize_for_pg

from ..config import settings
from ..db import get_db
from ..deps import bearer, viewer
from ..errors import ApiError
from ..llm.usage_ledger import summarize_analysis_usage
from ..models import (
    AgentSession,
    Job,
    Repo,
    RepoInsight,
    RepoSuggestion,
    SessionInsight,
    Turn,
    TurnFinding,
)
from ..pipeline.repo_synthesis import serialize_repo_insight, synthesize_repo_in_session
from ..pipeline.session_collation import collate_session_in_session, serialize_session_insight
from ..storage.transcripts import TranscriptStore
from .turns_ingest import _is_local_mode

router = APIRouter(prefix="/api/local/kiro")


class SuggestionStatusBody(BaseModel):
    status: Literal["open", "accepted", "dismissed"]


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt is not None else None


async def _require_local_or_viewer(
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> None:
    """Allow seamless local access on localhost/DEV_VIEWER_LOGIN; require auth on remote deployments."""
    if _is_local_mode():
        return
    token = bearer(request)
    if token and settings.ADMIN_TOKEN and hmac.compare_digest(token, settings.ADMIN_TOKEN):
        return
    await viewer(request, db)


def _serialize_suggestion(row: RepoSuggestion) -> dict[str, Any]:
    return {
        "id": int(row.id),
        "fingerprint": row.fingerprint,
        "kind": row.kind,
        "action": getattr(row, "action", None) or "edit_existing",
        "priority": getattr(row, "priority", None) or "must_do",
        "title": row.title,
        "statement": row.statement,
        "target_path": row.target_path,
        "draft_content": row.draft_content or "",
        "entity_key": row.entity_key,
        "session_count": int(row.session_count or 0),
        "occurrence_count": int(row.occurrence_count or 0),
        "evidence": row.evidence if isinstance(row.evidence, list) else [],
        "status": row.status,
        "first_seen_at": _iso(row.first_seen_at),
        "last_seen_at": _iso(row.last_seen_at),
    }


def _summarize_workspace_snapshot(snapshot: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(snapshot, dict):
        return None
    steering = snapshot.get("steering") or []
    skills = snapshot.get("skills") or []
    repo_docs = snapshot.get("repo_docs") or []
    mcp_servers = snapshot.get("mcp_servers") or []
    specs = snapshot.get("specs") or []
    return {
        "captured_at": snapshot.get("captured_at"),
        "steering": [
            {
                "path": item.get("path", ""),
                "scope": item.get("scope", "repo"),
                "inclusion": item.get("inclusion", "always"),
                "file_match_pattern": item.get("file_match_pattern"),
            }
            for item in steering
            if isinstance(item, dict)
        ],
        "skills": [
            {
                "name": item.get("name", ""),
                "path": item.get("path", ""),
                "description": item.get("description", ""),
            }
            for item in skills
            if isinstance(item, dict)
        ],
        "repo_docs": [
            {"path": item.get("path", "")}
            for item in repo_docs
            if isinstance(item, dict)
        ],
        "mcp_servers": [
            {
                "name": item.get("name", ""),
                "transport": item.get("transport", ""),
                "disabled": bool(item.get("disabled", False)),
            }
            for item in mcp_servers
            if isinstance(item, dict)
        ],
        "specs": [str(s) for s in specs if isinstance(s, str)],
    }


@router.get("/repos", dependencies=[Depends(_require_local_or_viewer)])
async def list_kiro_repos(db: Annotated[AsyncSession, Depends(get_db)]) -> dict[str, Any]:
    """List repositories that have captured Kiro V3 sessions with rollup metrics."""
    session_rows = (
        await db.execute(
            select(
                AgentSession.repo_id,
                func.count(AgentSession.id).label("sessions_count"),
                func.max(AgentSession.last_activity_at).label("last_activity_at"),
            )
            .group_by(AgentSession.repo_id)
        )
    ).all()
    if not session_rows:
        return {"repos": []}

    repo_ids = [int(r.repo_id) for r in session_rows]
    repos_by_id = {
        int(r.id): r
        for r in (await db.execute(select(Repo).where(Repo.id.in_(repo_ids)))).scalars().all()
    }

    turn_rows = (
        await db.execute(
            select(
                Turn.repo_id,
                func.count(Turn.id).label("turns_count"),
                func.coalesce(func.sum(Turn.credits), 0.0).label("total_credits"),
                func.coalesce(func.sum(Turn.failed_tool_calls), 0).label("failed_tool_calls"),
            )
            .where(Turn.repo_id.in_(repo_ids))
            .group_by(Turn.repo_id)
        )
    ).all()
    turns_by_repo = {int(r.repo_id): r for r in turn_rows}

    sugg_rows = (
        await db.execute(
            select(
                RepoSuggestion.repo_id,
                func.count(RepoSuggestion.id).label("open_suggestions"),
            )
            .where(RepoSuggestion.repo_id.in_(repo_ids), RepoSuggestion.status == "open")
            .group_by(RepoSuggestion.repo_id)
        )
    ).all()
    sugg_by_repo = {int(r.repo_id): int(r.open_suggestions) for r in sugg_rows}

    items: list[dict[str, Any]] = []
    for row in session_rows:
        repo_id = int(row.repo_id)
        repo = repos_by_id.get(repo_id)
        if repo is None:
            continue
        t = turns_by_repo.get(repo_id)
        items.append(
            {
                "owner": repo.owner,
                "name": repo.name,
                "full_name": f"{repo.owner}/{repo.name}",
                "sessions_count": int(row.sessions_count or 0),
                "turns_count": int(t.turns_count) if t else 0,
                "total_credits": round(float(t.total_credits), 4) if t else 0.0,
                "failed_tool_calls": int(t.failed_tool_calls) if t else 0,
                "open_suggestions": sugg_by_repo.get(repo_id, 0),
                "last_activity_at": _iso(row.last_activity_at),
            }
        )

    items.sort(key=lambda r: r["last_activity_at"] or "", reverse=True)
    return {"repos": items}


@router.get("/repos/{owner}/{name}", dependencies=[Depends(_require_local_or_viewer)])
async def get_kiro_repo_detail(
    owner: str,
    name: str,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """Return Kiro usage metrics, recent sessions, and actionable suggestions for one repository."""
    repo = (
        await db.execute(select(Repo).where(Repo.owner == owner, Repo.name == name))
    ).scalar_one_or_none()
    if repo is None:
        raise ApiError(404, "repo_not_found", f"repository {owner}/{name} not found")

    sessions = list(
        (
            await db.execute(
                select(AgentSession)
                .where(AgentSession.repo_id == repo.id)
                .order_by(desc(AgentSession.last_activity_at), desc(AgentSession.id))
            )
        ).scalars().all()
    )
    turns = list(
        (
            await db.execute(
                select(Turn)
                .where(Turn.repo_id == repo.id)
                .order_by(Turn.session_id, Turn.turn_index)
            )
        ).scalars().all()
    )
    findings = list(
        (
            await db.execute(select(TurnFinding).where(TurnFinding.repo_id == repo.id))
        ).scalars().all()
    )
    suggestions = list(
        (
            await db.execute(
                select(RepoSuggestion)
                .where(RepoSuggestion.repo_id == repo.id)
            )
        ).scalars().all()
    )

    total_credits = 0.0
    total_duration_ms = 0
    total_tool_calls = 0
    failed_tool_calls = 0
    analyzed_turns = 0
    models_counter: Counter[str] = Counter()
    steering_counter: Counter[str] = Counter()
    tool_totals: dict[str, list[int]] = defaultdict(lambda: [0, 0])  # [calls, errors]

    turns_by_session: dict[int, list[Turn]] = defaultdict(list)
    session_model_map = {int(s.id): (s.model_id or "unknown") for s in sessions}

    for t in turns:
        turns_by_session[int(t.session_id)].append(t)
        if t.credits is not None:
            total_credits += float(t.credits)
        if t.duration_ms is not None:
            total_duration_ms += int(t.duration_ms)
        total_tool_calls += int(t.tool_calls_count or 0)
        failed_tool_calls += int(t.failed_tool_calls or 0)
        if t.status == "done":
            analyzed_turns += 1
        models_counter[session_model_map.get(int(t.session_id), "unknown")] += 1

        for sp in (t.steering_loaded or []):
            if isinstance(sp, str) and sp:
                steering_counter[sp] += 1

        parsed = t.parsed if isinstance(t.parsed, dict) else {}
        for tc in parsed.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            tname = str(tc.get("tool_name") or tc.get("name") or "unknown")
            tool_totals[tname][0] += 1
            if tc.get("is_error") or tc.get("status") in ("error", "failed", "denied"):
                tool_totals[tname][1] += 1

    findings_by_session: Counter[int] = Counter()
    friction_entities: dict[str, dict[str, Any]] = {}
    friction_sessions: dict[str, set[int]] = {}
    for f in findings:
        findings_by_session[int(f.session_id)] += 1
        if f.kind in ("friction", "efficiency") and f.entity_key:
            bucket = friction_entities.setdefault(
                f.entity_key,
                {"entity_key": f.entity_key, "count": 0, "sessions": 0},
            )
            bucket["count"] += 1
            friction_sessions.setdefault(f.entity_key, set()).add(int(f.session_id))
    for ek, sset in friction_sessions.items():
        friction_entities[ek]["sessions"] = len(sset)

    tools_summary = [
        {
            "name": tool_name,
            "calls": counts[0],
            "errors": counts[1],
            "error_rate": round(counts[1] / counts[0], 4) if counts[0] else 0.0,
        }
        for tool_name, counts in sorted(tool_totals.items(), key=lambda kv: (-kv[1][0], kv[0]))
    ]
    steering_summary = [
        {"path": path, "turns": count}
        for path, count in steering_counter.most_common(20)
    ]
    top_friction = sorted(
        friction_entities.values(),
        key=lambda x: (-x["sessions"], -x["count"], x["entity_key"]),
    )[:15]

    latest_snapshot = None
    for s in sessions:
        if isinstance(s.workspace_snapshot, dict):
            latest_snapshot = _summarize_workspace_snapshot(s.workspace_snapshot)
            break

    status_rank = {"open": 0, "accepted": 1, "dismissed": 2}
    priority_rank = {"must_do": 0, "recommended": 1}
    suggestions.sort(
        key=lambda row: (
            status_rank.get(row.status, 9),
            priority_rank.get(getattr(row, "priority", "must_do"), 1),
            -int(row.session_count or 0),
            -int(row.occurrence_count or 0),
            int(row.id),
        )
    )

    session_ids = [int(s.id) for s in sessions]
    session_insights_by_sid: dict[int, SessionInsight] = {}
    if session_ids:
        for si in (
            await db.execute(select(SessionInsight).where(SessionInsight.session_id.in_(session_ids)))
        ).scalars().all():
            session_insights_by_sid[int(si.session_id)] = si

    session_items: list[dict[str, Any]] = []
    for s in sessions[:30]:
        sturns = turns_by_session.get(int(s.id), [])
        scredits = sum(float(t.credits or 0.0) for t in sturns)
        sdur = sum(int(t.duration_ms or 0) for t in sturns)
        sfail = sum(int(t.failed_tool_calls or 0) for t in sturns)
        si = session_insights_by_sid.get(int(s.id))
        session_items.append(
            {
                "id": int(s.id),
                "external_session_id": s.external_session_id,
                "title": s.title or s.external_session_id,
                "model_id": s.model_id,
                "agent_mode": s.agent_mode,
                "capture_mode": s.capture_mode,
                "turns_count": len(sturns),
                "total_credits": round(scredits, 4),
                "total_duration_ms": sdur,
                "failed_tool_calls": sfail,
                "findings_count": findings_by_session.get(int(s.id), 0),
                "outcome": si.outcome if si and si.status == "done" else None,
                "human_interventions": int(si.human_interventions) if si and si.status == "done" else None,
                "session_summary": si.session_summary if si and si.status == "done" else None,
                "started_at": _iso(s.started_at),
                "last_activity_at": _iso(s.last_activity_at),
            }
        )

    latest_insight_row = (
        await db.execute(
            select(RepoInsight)
            .where(RepoInsight.repo_id == repo.id, RepoInsight.status == "done")
            .order_by(desc(RepoInsight.created_at), desc(RepoInsight.id))
            .limit(1)
        )
    ).scalar_one_or_none()
    analysis_usage = await summarize_analysis_usage(db, repo_id=int(repo.id))

    from ..pipeline.session_collation import repo_pending_collations_count, repo_pending_turns_count

    pending_turns = await repo_pending_turns_count(db, int(repo.id))
    pending_collations = await repo_pending_collations_count(db, int(repo.id))
    synth_jobs = (
        await db.execute(
            select(Job.payload).where(
                Job.type == "synthesize_repo",
                Job.status.in_(["queued", "running"]),
            )
        )
    ).scalars().all()
    pending_synthesis = sum(
        1 for p in synth_jobs if isinstance(p, dict) and str(p.get("repo_id")) == str(repo.id)
    )

    return {
        "repo": {
            "owner": repo.owner,
            "name": repo.name,
            "full_name": f"{repo.owner}/{repo.name}",
        },
        "pipeline_status": {
            "pending_turns": pending_turns,
            "pending_collations": pending_collations,
            "pending_synthesis": pending_synthesis,
        },
        "summary": {
            "sessions_count": len(sessions),
            "collated_sessions_count": sum(1 for si in session_insights_by_sid.values() if si.status == "done"),
            "turns_count": len(turns),
            "analyzed_turns": analyzed_turns,
            "total_credits": round(total_credits, 4),
            "total_duration_ms": total_duration_ms,
            "total_tool_calls": total_tool_calls,
            "failed_tool_calls": failed_tool_calls,
            "failure_rate": round(failed_tool_calls / total_tool_calls, 4) if total_tool_calls else None,
            "open_suggestions": sum(1 for s in suggestions if s.status == "open"),
            "models": dict(models_counter),
            "tools": tools_summary,
            "steering_loaded": steering_summary,
            "top_friction_entities": top_friction,
            "workspace_snapshot": latest_snapshot,
        },
        "analysis_usage": analysis_usage,
        "latest_insight": serialize_repo_insight(latest_insight_row) if latest_insight_row else None,
        "suggestions": [_serialize_suggestion(s) for s in suggestions],
        "sessions": session_items,
    }


@router.get("/sessions/{session_ref}", dependencies=[Depends(_require_local_or_viewer)])
async def get_kiro_session_detail(
    session_ref: str,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """Return turn-by-turn breakdown, collated SessionInsight, and findings for one Kiro session."""
    session_row: AgentSession | None = None
    if session_ref.isdigit():
        session_row = await db.get(AgentSession, int(session_ref))
    if session_row is None:
        session_row = (
            await db.execute(
                select(AgentSession)
                .where(AgentSession.external_session_id == session_ref)
                .order_by(desc(AgentSession.last_activity_at), desc(AgentSession.id))
                .limit(1)
            )
        ).scalar_one_or_none()
    if session_row is None:
        raise ApiError(404, "session_not_found", f"session {session_ref} not found")

    repo = await db.get(Repo, session_row.repo_id)
    turns = list(
        (
            await db.execute(
                select(Turn)
                .where(Turn.session_id == session_row.id)
                .order_by(Turn.turn_index)
            )
        ).scalars().all()
    )
    findings = list(
        (
            await db.execute(
                select(TurnFinding)
                .where(TurnFinding.session_id == session_row.id)
                .order_by(TurnFinding.id)
            )
        ).scalars().all()
    )
    findings_by_turn: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for f in findings:
        findings_by_turn[int(f.turn_id)].append(
            {
                "id": int(f.id),
                "kind": f.kind,
                "type": f.type,
                "statement": f.statement,
                "entity_key": f.entity_key,
                "rule_ref": f.rule_ref,
                "quote": f.quote,
                "source": f.source,
            }
        )

    turn_items: list[dict[str, Any]] = []
    for t in turns:
        parsed = t.parsed if isinstance(t.parsed, dict) else {}
        tier0 = t.tier0_signals if isinstance(t.tier0_signals, dict) else {}
        turn_items.append(
            {
                "id": int(t.id),
                "turn_index": int(t.turn_index),
                "execution_id": t.execution_id,
                "prompt": t.prompt,
                "stop_reason": t.stop_reason,
                "credits": round(float(t.credits), 4) if t.credits is not None else None,
                "duration_ms": int(t.duration_ms) if t.duration_ms is not None else None,
                "tool_calls_count": int(t.tool_calls_count or 0),
                "failed_tool_calls": int(t.failed_tool_calls or 0),
                "steering_loaded": t.steering_loaded if isinstance(t.steering_loaded, list) else [],
                "status": t.status,
                "analysis_model": t.analysis_model,
                "analysis_error": t.analysis_error,
                "started_at": _iso(t.started_at),
                "ended_at": _iso(t.ended_at),
                "tool_calls": parsed.get("tool_calls") or [],
                "subagents": parsed.get("subagents") or [],
                "flags": tier0.get("flags") or [],
                "entities": tier0.get("entities") or [],
                "context_usage_pct": tier0.get("context_usage_pct"),
                "context_delta_pct": tier0.get("context_delta_pct"),
                "turn_evaluation": tier0.get("turn_evaluation"),
                "context_assessment": tier0.get("context_assessment"),
                "rejected_llm": int(tier0.get("rejected_llm") or 0),
                "findings": findings_by_turn.get(int(t.id), []),
            }
        )

    session_insight_row = (
        await db.execute(select(SessionInsight).where(SessionInsight.session_id == session_row.id))
    ).scalar_one_or_none()
    sess_usage = await summarize_analysis_usage(db, session_id=int(session_row.id))

    return {
        "repo": {
            "owner": repo.owner if repo else "",
            "name": repo.name if repo else "",
            "full_name": f"{repo.owner}/{repo.name}" if repo else "",
        },
        "session": {
            "id": int(session_row.id),
            "external_session_id": session_row.external_session_id,
            "title": session_row.title or session_row.external_session_id,
            "model_id": session_row.model_id,
            "agent_mode": session_row.agent_mode,
            "capture_mode": session_row.capture_mode,
            "workspace_paths": session_row.workspace_paths or [],
            "workspace_snapshot": _summarize_workspace_snapshot(session_row.workspace_snapshot),
            "running_state": session_row.running_state or {},
            "started_at": _iso(session_row.started_at),
            "last_activity_at": _iso(session_row.last_activity_at),
        },
        "session_insight": serialize_session_insight(session_insight_row) if session_insight_row else None,
        "analysis_usage": sess_usage,
        "turns": turn_items,
    }


@router.post("/suggestions/{suggestion_id}/status", dependencies=[Depends(_require_local_or_viewer)])
async def update_suggestion_status(
    suggestion_id: int,
    body: SuggestionStatusBody,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """Mark a suggestion as accepted, dismissed, or open again."""
    row = await db.get(RepoSuggestion, suggestion_id)
    if row is None:
        raise ApiError(404, "suggestion_not_found", f"suggestion {suggestion_id} not found")
    row.status = body.status
    await db.commit()
    await db.refresh(row)
    return {"suggestion": _serialize_suggestion(row)}


class ReanalyzeBody(BaseModel):
    owner: str | None = None
    name: str | None = None
    failed_only: bool = False


@router.post("/reanalyze", dependencies=[Depends(_require_local_or_viewer)])
async def reanalyze_turns(
    body: ReanalyzeBody,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """Re-enqueue previously ingested turns in turn_index order so updated prompts/backends re-run cleanly."""
    from ..jobs.queue import enqueue

    stmt = select(Turn).order_by(Turn.session_id, Turn.turn_index)
    repo_id: int | None = None
    if body.owner and body.name:
        repo = (
            await db.execute(select(Repo).where(Repo.owner == body.owner, Repo.name == body.name))
        ).scalar_one_or_none()
        if repo is None:
            raise ApiError(404, "repo_not_found", f"repository {body.owner}/{body.name} not found")
        repo_id = int(repo.id)
        stmt = stmt.where(Turn.repo_id == repo.id)
    if body.failed_only:
        stmt = stmt.where((Turn.analysis_error.is_not(None)) | (Turn.analysis_model.is_(None)))

    turns = list((await db.execute(stmt)).scalars().all())
    if not body.failed_only and turns:
        sess_ids = sorted({int(t.session_id) for t in turns})
        sessions = list(
            (await db.execute(select(AgentSession).where(AgentSession.id.in_(sess_ids)))).scalars().all()
        )
        for s in sessions:
            s.running_state = {}

    base_ts = datetime.now(UTC) - timedelta(seconds=10)
    queued = 0
    for idx, t in enumerate(turns):
        t.status = "queued"
        t.analysis_error = None
        if not body.failed_only:
            t.analysis_model = None
        await enqueue(
            db,
            "analyze_turn",
            {"turn_id": int(t.id)},
            run_after=base_ts + timedelta(milliseconds=idx),
        )
        queued += 1
    await db.commit()
    return {"queued_turns": queued, "repo_id": repo_id}


class RefreshBody(BaseModel):
    owner: str | None = None
    name: str | None = None
    purge_sessions: bool = False
    reparse_transcripts: bool = True
    reset_suggestions: bool = True
    reset_all_suggestions: bool = False
    include_synthesis: bool = True
    window_sessions: int = 30


@router.post("/refresh", dependencies=[Depends(_require_local_or_viewer)])
async def refresh_kiro_analysis(
    body: RefreshBody,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """Reset Kiro analysis state from scratch without uninstalling/reinstalling Unpack.

    - `purge_sessions=False` (default): re-parses stored raw transcripts with the latest parser &
      Tier 0 telemetry, resets session running state, clears stale findings/insights/open suggestions,
      and re-queues every turn in strict turn_index order followed by cross-session repo synthesis.
    - `purge_sessions=True`: clears Kiro sessions/turns/findings/insights/open suggestions for the
      target repo(s) so the local CLI can re-sync every session cleanly from `~/.kiro/sessions/v3/`.
    """
    from ..jobs.queue import enqueue

    repos: list[Repo] = []
    if body.owner and body.name:
        repo = (
            await db.execute(select(Repo).where(Repo.owner == body.owner, Repo.name == body.name))
        ).scalar_one_or_none()
        if repo is None:
            raise ApiError(404, "repo_not_found", f"repository {body.owner}/{body.name} not found")
        repos = [repo]
    else:
        repo_ids: set[int] = set()
        for model_cls in (AgentSession, RepoSuggestion, RepoInsight):
            rows = (await db.execute(select(model_cls.repo_id).distinct())).scalars().all()
            repo_ids.update(int(rid) for rid in rows if rid is not None)
        if repo_ids:
            repos = list(
                (await db.execute(select(Repo).where(Repo.id.in_(sorted(repo_ids))).order_by(Repo.id))).scalars().all()
            )

    repo_ids_list = [int(r.id) for r in repos]
    repo_names = [f"{r.owner}/{r.name}" for r in repos]
    if not repo_ids_list:
        return {
            "mode": "purge" if body.purge_sessions else "reparse_and_reanalyze",
            "repos_affected": [],
            "sessions_cleared": 0,
            "turns_reparsed": 0,
            "turns_queued": 0,
            "suggestions_cleared": 0,
            "insights_cleared": 0,
            "synthesis_jobs_queued": 0,
        }

    # Cancel stale queued/failed Kiro jobs via bulk SQL DELETE (safe against concurrent worker claims).
    if not (body.owner and body.name):
        await db.execute(
            delete(Job).where(
                Job.type.in_(["analyze_turn", "collate_session", "synthesize_repo"]),
                Job.status.in_(["queued", "failed"]),
            )
        )
    else:
        affected_turn_ids = {
            int(tid)
            for tid in (await db.execute(select(Turn.id).where(Turn.repo_id.in_(repo_ids_list)))).scalars().all()
        }
        affected_session_ids = {
            int(sid)
            for sid in (
                await db.execute(select(AgentSession.id).where(AgentSession.repo_id.in_(repo_ids_list)))
            ).scalars().all()
        }
        repo_id_set = set(repo_ids_list)
        job_rows = (
            await db.execute(
                select(Job.id, Job.type, Job.payload).where(
                    Job.type.in_(["analyze_turn", "collate_session", "synthesize_repo"]),
                    Job.status.in_(["queued", "failed"]),
                )
            )
        ).all()
        stale_job_ids: list[int] = []
        for job_id, job_type, payload in job_rows:
            p = payload if isinstance(payload, dict) else {}
            try:
                if (
                    (job_type == "analyze_turn" and int(p.get("turn_id") or -1) in affected_turn_ids)
                    or (job_type == "collate_session" and int(p.get("session_id") or -1) in affected_session_ids)
                    or (job_type == "synthesize_repo" and int(p.get("repo_id") or -1) in repo_id_set)
                ):
                    stale_job_ids.append(int(job_id))
            except (TypeError, ValueError):
                continue
        if stale_job_ids:
            await db.execute(
                delete(Job).where(
                    Job.id.in_(stale_job_ids),
                    Job.status.in_(["queued", "failed"]),
                )
            )

    await db.execute(delete(SessionInsight).where(SessionInsight.repo_id.in_(repo_ids_list)))
    insights_del = await db.execute(delete(RepoInsight).where(RepoInsight.repo_id.in_(repo_ids_list)))
    insights_cleared = int(insights_del.rowcount or 0)

    suggestions_cleared = 0
    if body.reset_suggestions or body.reset_all_suggestions:
        sugg_stmt = delete(RepoSuggestion).where(RepoSuggestion.repo_id.in_(repo_ids_list))
        if not body.reset_all_suggestions:
            sugg_stmt = sugg_stmt.where(RepoSuggestion.status == "open")
        sugg_del = await db.execute(sugg_stmt)
        suggestions_cleared = int(sugg_del.rowcount or 0)

    if body.purge_sessions:
        sess_del = await db.execute(delete(AgentSession).where(AgentSession.repo_id.in_(repo_ids_list)))
        sessions_cleared = int(sess_del.rowcount or 0)
        await db.commit()
        return {
            "mode": "purge",
            "repos_affected": repo_names,
            "sessions_cleared": sessions_cleared,
            "turns_reparsed": 0,
            "turns_queued": 0,
            "suggestions_cleared": suggestions_cleared,
            "insights_cleared": insights_cleared,
            "synthesis_jobs_queued": 0,
        }

    # Server-side full re-parse + sequential re-analysis from stored transcripts.
    sessions = list(
        (await db.execute(select(AgentSession).where(AgentSession.repo_id.in_(repo_ids_list)))).scalars().all()
    )
    sessions_by_id = {int(s.id): s for s in sessions}
    for s in sessions:
        s.running_state = {}

    await db.execute(delete(TurnFinding).where(TurnFinding.repo_id.in_(repo_ids_list)))

    turns = list(
        (
            await db.execute(
                select(Turn)
                .where(Turn.repo_id.in_(repo_ids_list))
                .order_by(Turn.session_id, Turn.turn_index)
            )
        ).scalars().all()
    )

    store = TranscriptStore()
    prev_ctx_by_session: dict[int, float | None] = {}
    turns_reparsed = 0
    base_ts = datetime.now(UTC) - timedelta(seconds=10)

    for idx, t in enumerate(turns):
        sess = sessions_by_id.get(int(t.session_id))
        if body.reparse_transcripts and t.transcript_uri and sess is not None:
            try:
                raw_obj = store.read_turn(t.transcript_uri)
                if isinstance(raw_obj, dict) and isinstance(raw_obj.get("lines"), list):
                    raw_sess = raw_obj.get("session") if isinstance(raw_obj.get("session"), dict) else {}
                    raw_subs = raw_obj.get("sub_executions") if isinstance(raw_obj.get("sub_executions"), dict) else {}
                    parsed_sess = parse_kiro_session(
                        session_meta=raw_sess,
                        lines=raw_obj["lines"],
                        sub_executions=raw_subs,
                        start_turn_index=int(t.turn_index),
                    )
                    parsed_turn = parsed_sess.turns[0] if parsed_sess.turns else None
                    if parsed_turn is not None:
                        avail_skills = [
                            str(sk.get("name") or "")
                            for sk in (sess.workspace_snapshot or {}).get("skills", [])
                            if isinstance(sk, dict) and sk.get("name")
                        ]
                        tier0 = sanitize_for_pg(
                            extract_tier0_signals(
                                parsed_turn,
                                available_skills=avail_skills,
                                prev_context_usage_pct=prev_ctx_by_session.get(int(t.session_id)),
                            )
                        )
                        t.parsed = sanitize_for_pg(parsed_turn.as_dict())
                        t.tier0_signals = tier0
                        t.tool_calls_count = int(tier0.get("total_tool_calls", 0))
                        t.failed_tool_calls = int(tier0.get("failed_tool_calls", 0))
                        t.steering_loaded = sanitize_for_pg(list(parsed_turn.steering_loaded))
                        if parsed_turn.credits is not None:
                            t.credits = parsed_turn.credits
                        if parsed_turn.duration_ms is not None:
                            t.duration_ms = parsed_turn.duration_ms
                        raw_ctx = tier0.get("context_usage_pct")
                        if isinstance(raw_ctx, (int, float)):
                            prev_ctx_by_session[int(t.session_id)] = float(raw_ctx)
                        turns_reparsed += 1
            except (OSError, ValueError):
                pass
        elif isinstance(t.tier0_signals, dict):
            raw_ctx = t.tier0_signals.get("context_usage_pct")
            if isinstance(raw_ctx, (int, float)):
                prev_ctx_by_session[int(t.session_id)] = float(raw_ctx)

        t.status = "queued"
        t.analysis_model = None
        t.analysis_error = None
        await enqueue(
            db,
            "analyze_turn",
            {"turn_id": int(t.id)},
            run_after=base_ts + timedelta(milliseconds=idx),
        )

    # Strict tier progression: only enqueue Tier 1 `analyze_turn` jobs here.
    # Once all Tier 1 turns for a repo finish, Tier 2 `collate_session` runs automatically,
    # and once all Tier 2 collations for that repo finish, Tier 3 `synthesize_repo` triggers automatically.
    await db.commit()
    return {
        "mode": "reparse_and_reanalyze",
        "repos_affected": repo_names,
        "sessions_cleared": 0,
        "turns_reparsed": turns_reparsed,
        "turns_queued": len(turns),
        "session_collations_queued": 0,
        "suggestions_cleared": suggestions_cleared,
        "insights_cleared": insights_cleared,
        "synthesis_jobs_queued": 0,
    }


class SynthesizeRepoBody(BaseModel):
    window_sessions: int = 30
    run_inline: bool = True


@router.post("/repos/{owner}/{name}/synthesize", dependencies=[Depends(_require_local_or_viewer)])
async def synthesize_repo_endpoint(
    owner: str,
    name: str,
    body: SynthesizeRepoBody,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """Run (or queue) a single cross-session LLM synthesis over the repository's analyzed sessions."""
    from ..jobs.queue import enqueue

    repo = (
        await db.execute(select(Repo).where(Repo.owner == owner, Repo.name == name))
    ).scalar_one_or_none()
    if repo is None:
        raise ApiError(404, "repo_not_found", f"repository {owner}/{name} not found")

    window = max(1, min(int(body.window_sessions or 30), 100))
    if not body.run_inline:
        job_id = await enqueue(db, "synthesize_repo", {"repo_id": int(repo.id), "window_sessions": window})
        await db.commit()
        return {"status": "queued", "job_id": job_id}

    return await synthesize_repo_in_session(db, int(repo.id), window_sessions=window)


@router.get("/repos/{owner}/{name}/insights", dependencies=[Depends(_require_local_or_viewer)])
async def list_repo_insights(
    owner: str,
    name: str,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """List synthesized cross-session insights for a repository, newest first."""
    repo = (
        await db.execute(select(Repo).where(Repo.owner == owner, Repo.name == name))
    ).scalar_one_or_none()
    if repo is None:
        raise ApiError(404, "repo_not_found", f"repository {owner}/{name} not found")

    rows = list(
        (
            await db.execute(
                select(RepoInsight)
                .where(RepoInsight.repo_id == repo.id)
                .order_by(desc(RepoInsight.created_at), desc(RepoInsight.id))
                .limit(10)
            )
        ).scalars().all()
    )
    items = [serialize_repo_insight(r) for r in rows]
    return {
        "repo": {"owner": repo.owner, "name": repo.name, "full_name": f"{repo.owner}/{repo.name}"},
        "latest": items[0] if items else None,
        "insights": items,
    }


class CollateSessionBody(BaseModel):
    run_inline: bool = True


@router.post("/sessions/{session_ref}/collate", dependencies=[Depends(_require_local_or_viewer)])
async def collate_session_endpoint(
    session_ref: str,
    body: CollateSessionBody,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """Run (or queue) Tier 2 holistic session collation for one session."""
    from ..jobs.queue import enqueue

    session_row: AgentSession | None = None
    if session_ref.isdigit():
        session_row = await db.get(AgentSession, int(session_ref))
    if session_row is None:
        session_row = (
            await db.execute(
                select(AgentSession)
                .where(AgentSession.external_session_id == session_ref)
                .order_by(desc(AgentSession.last_activity_at), desc(AgentSession.id))
                .limit(1)
            )
        ).scalar_one_or_none()
    if session_row is None:
        raise ApiError(404, "session_not_found", f"session {session_ref} not found")

    if not body.run_inline:
        job_id = await enqueue(
            db,
            "collate_session",
            {"session_id": int(session_row.id)},
            dedupe_key=f"collate:{session_row.id}",
        )
        await db.commit()
        return {"status": "queued", "job_id": job_id}

    res = await collate_session_in_session(db, int(session_row.id), auto_trigger_repo=True)
    await db.commit()
    return res


@router.get("/usage", dependencies=[Depends(_require_local_or_viewer)])
async def get_analysis_usage(
    db: Annotated[AsyncSession, Depends(get_db)],
    owner: str | None = None,
    name: str | None = None,
    days: int | None = None,
) -> dict[str, Any]:
    """Return universal Unpack analysis LLM usage & cost breakdown (credits, tokens, USD, MCP calls)."""
    repo_id: int | None = None
    repo_label: str | None = None
    if owner and name:
        repo = (
            await db.execute(select(Repo).where(Repo.owner == owner, Repo.name == name))
        ).scalar_one_or_none()
        if repo is None:
            raise ApiError(404, "repo_not_found", f"repository {owner}/{name} not found")
        repo_id = int(repo.id)
        repo_label = f"{repo.owner}/{repo.name}"
    summary = await summarize_analysis_usage(db, repo_id=repo_id, days=days)
    return {
        "repo": repo_label,
        "days": days,
        "usage": summary,
    }
