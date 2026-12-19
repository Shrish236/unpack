"""Tier 2 Automatic Single-Session Collation (with read-only Unpack MCP drill-down).

Runs ONCE per session (debounced after the last turn finishes) to evaluate the entire session
holistically without overloading context:
- Did the session go down the right path or detour/backtrack?
- Were the right workspace skills and steering files used?
- Where did the agent get confused, loop, or get stuck?
- How many times and how did the human have to intervene/guide the agent?
- Overall context health and root-cause collated findings across turns.

On-demand drill-down: attaches the read-only `unpack_db` MCP server (`MCPScope(repo_id, session_id)`)
so the analyzer can inspect specific turns or steering files when the compact digest isn't enough.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..db import session_scope
from ..jobs.queue import enqueue
from ..llm.agent_config import MCPScope
from ..llm.client import LLMClient, get_llm_client, run_structured_llm
from ..llm.usage_ledger import record_llm_runs
from ..models import AgentSession, Job, RepoInsight, SessionInsight, Turn, TurnFinding
from .kiro_transcript import sanitize_for_pg

log = logging.getLogger("unpack.session_collation")

SESSION_COLLATION_PROMPT_VERSION = 1


class SessionConfusionEvent(BaseModel):
    turns: list[int] = Field(default_factory=list)
    description: str = Field(min_length=4, max_length=320)
    resolution: str = Field(default="", max_length=240)


class SessionSkillsAssessment(BaseModel):
    skills_used: list[str] = Field(default_factory=list)
    skills_missed: list[str] = Field(default_factory=list)
    notes: str = Field(default="", max_length=400)


class SessionSteeringAssessment(BaseModel):
    steering_effective: list[str] = Field(default_factory=list)
    steering_ignored_or_noisy: list[str] = Field(default_factory=list)
    notes: str = Field(default="", max_length=400)


class SessionContextVerdict(BaseModel):
    helped: bool = True
    issues: list[str] = Field(default_factory=list)
    summary: str = Field(default="", max_length=400)


class SessionCollatedFinding(BaseModel):
    kind: Literal["behaviour", "skill", "tool", "context", "friction"]
    title: str = Field(min_length=4, max_length=140)
    statement: str = Field(min_length=4, max_length=300)
    evidence_finding_ids: list[int] = Field(default_factory=list)


class SessionCollationOutput(BaseModel):
    outcome: Literal["smooth", "course_corrected", "struggled", "looped", "unknown"] = "unknown"
    session_summary: str = Field(min_length=4, max_length=700)
    path_assessment: str = Field(min_length=4, max_length=600)
    confusion_and_loops: list[SessionConfusionEvent] = Field(default_factory=list)
    human_guidance_summary: str = Field(default="", max_length=500)
    skills_assessment: SessionSkillsAssessment = Field(default_factory=SessionSkillsAssessment)
    steering_assessment: SessionSteeringAssessment = Field(default_factory=SessionSteeringAssessment)
    context_verdict: SessionContextVerdict = Field(default_factory=SessionContextVerdict)
    collated_findings: list[SessionCollatedFinding] = Field(default_factory=list)


_SESSION_COLLATION_SYSTEM_PROMPT = """You are Unpack's Tier 2 session analyzer.

You are given a compact overview of ONE complete AI coding session:
- Session identifiers (`repo_id`, `session_id`, `external_session_id`), total credits, turn count, peak context usage, and human intervention count.
- A 1-line-per-turn timeline (`T1..TN`, each with its `turn_id`).
- Verified Tier 0 / Tier 1 findings (`[F#<id>]`) from individual turns.
- Available `.kiro/steering/` and `.kiro/skills/` inventory (names + load counts).

If you need deeper details for this session or a specific turn (full prompt, tool outputs, or a full steering/skill file),
you may call the read-only `@unpack_db` MCP tools (`get_session_overview(session_id=...)`, `get_turn_detail(turn_id=...)` or
`get_turn_detail(session_id=..., turn_index=...)`, `search_repo_findings`, `get_workspace_config`), ONLY when necessary so we conserve credits.

Your job for this entire session:
1. Summarize what the developer set out to do and what was achieved (`session_summary`, `outcome`).
2. Evaluate the trajectory (`path_assessment`): did the agent take the right path, or detour/backtrack?
3. Identify any confusion, retry loops, or stuck moments (`confusion_and_loops`).
4. Summarize how the human had to guide or correct the agent (`human_guidance_summary`).
5. Evaluate workspace skills (`skills_assessment`: right skills used vs missed) and steering (`steering_assessment`: effective vs ignored/noisy).
6. Evaluate context hygiene across the full session (`context_verdict`).
7. Produce deduplicated root-cause `collated_findings` referencing real `[F#<id>]` IDs from this session. Never invent finding IDs.
"""


def _count_human_interventions(turns: list[Turn], findings: list[TurnFinding]) -> int:
    """Count distinct turns where the developer had to steer, deny, revert, or correct the agent."""
    intervened_turns: set[int] = set()
    for t in turns:
        t0 = t.tier0_signals if isinstance(t.tier0_signals, dict) else {}
        flags = {fl.get("flag") for fl in (t0.get("flags") or []) if isinstance(fl, dict)}
        if flags & {"mid_turn_steer", "permission_denied", "checkpoint_revert", "correction_heuristic"}:
            intervened_turns.add(int(t.id))
    for f in findings:
        if f.type in ("correction", "redirect", "permission_denied", "rollback"):
            intervened_turns.add(int(f.turn_id))
    return len(intervened_turns)


async def build_session_digest(db: AsyncSession, session_id: int) -> dict[str, Any] | None:
    """Build a compact, overload-free digest of one session + its Tier 0/1 findings."""
    sess = await db.get(AgentSession, session_id)
    if sess is None:
        return None
    turns = list(
        (await db.execute(select(Turn).where(Turn.session_id == sess.id).order_by(Turn.turn_index))).scalars().all()
    )
    findings = list(
        (await db.execute(select(TurnFinding).where(TurnFinding.session_id == sess.id).order_by(TurnFinding.id)))
        .scalars()
        .all()
    )

    total_credits = round(sum(float(t.credits or 0.0) for t in turns), 4)
    total_tools = sum(int(t.tool_calls_count or 0) for t in turns)
    failed_tools = sum(int(t.failed_tool_calls or 0) for t in turns)
    peak_ctx: float | None = None
    compactions = 0
    steering_counts: dict[str, int] = {}

    for t in turns:
        t0 = t.tier0_signals if isinstance(t.tier0_signals, dict) else {}
        ctx = t0.get("context_usage_pct")
        if isinstance(ctx, (int, float)):
            peak_ctx = max(peak_ctx, float(ctx)) if peak_ctx is not None else float(ctx)
        compactions += int(t0.get("compaction_count") or 0)
        for st in (t.steering_loaded or []):
            steering_counts[str(st)] = steering_counts.get(str(st), 0) + 1

    human_interventions = _count_human_interventions(turns, findings)
    valid_finding_ids = {int(f.id) for f in findings}

    lines: list[str] = [
        f"## SESSION: {sess.title or sess.external_session_id}",
        f"Identifiers (for @unpack_db MCP queries): repo_id={sess.repo_id}, session_id={sess.id}, external_session_id={sess.external_session_id}",
        (
            f"Stats: turns={len(turns)}, credits={total_credits:.2f}, tools={total_tools} (failed={failed_tools}), "
            f"human_interventions={human_interventions}, "
            f"peak_context={f'{peak_ctx:.1f}%' if peak_ctx is not None else 'n/a'}, compactions={compactions}"
        ),
    ]
    rs = sess.running_state if isinstance(sess.running_state, dict) else {}
    if rs.get("goal"):
        lines.append(f"Goal: {str(rs['goal'])[:260]}")
    if rs.get("summary"):
        lines.append(f"Rolling summary: {str(rs['summary'])[:400]}")

    snap = sess.workspace_snapshot if isinstance(sess.workspace_snapshot, dict) else {}
    steering_cfg = snap.get("steering") or []
    skills_cfg = snap.get("skills") or []
    lines.append("\n## WORKSPACE STEERING & SKILLS")
    if steering_cfg:
        for st in steering_cfg[:15]:
            if isinstance(st, dict):
                p = str(st.get("path") or "")
                lines.append(
                    f"- steering {p} (inclusion={st.get('inclusion', 'always')}, loaded_in_turns={steering_counts.get(p, 0)})"
                )
    else:
        lines.append("- (no steering files)")
    if skills_cfg:
        for sk in skills_cfg[:15]:
            if isinstance(sk, dict):
                lines.append(f"- skill:{sk.get('name')} — {str(sk.get('description') or '')[:120]}")
    else:
        lines.append("- (no workspace skills)")

    lines.append(f"\n## COMPACT TURN TIMELINE ({len(turns)} turns — use MCP `get_turn_detail(turn_id)` for full details)")
    for t in turns[:60]:
        t0 = t.tier0_signals if isinstance(t.tier0_signals, dict) else {}
        ctx = t0.get("context_usage_pct")
        ctx_str = f"ctx={float(ctx):.0f}%" if isinstance(ctx, (int, float)) else "ctx=?"
        flags = [str(fl.get("flag")) for fl in (t0.get("flags") or []) if isinstance(fl, dict)]
        edited = [str(p) for p in (t0.get("edited_files") or [])[:4]]
        prompt_snip = (t.prompt or "(no prompt)").replace("\n", " ")[:130]
        bits = [
            f"T{t.turn_index} (turn_id={t.id})",
            f"tools={t.tool_calls_count}/{t.failed_tool_calls}err",
            ctx_str,
        ]
        if edited:
            bits.append(f"edited=[{','.join(edited)}]")
        if flags:
            bits.append(f"flags=[{','.join(flags[:5])}]")
        lines.append(f"- {' | '.join(bits)} :: \"{prompt_snip}\"")

    lines.append(f"\n## VERIFIED TURN FINDINGS ({len(findings)} total)")
    if not findings:
        lines.append("(no turn findings extracted)")
    else:
        for f in findings[:80]:
            extra = [f"kind={f.kind}", f"type={f.type}"]
            if f.entity_key:
                extra.append(f"entity={f.entity_key}")
            if f.rule_ref:
                extra.append(f"rule={f.rule_ref}")
            lines.append(
                f"- [F#{f.id}] (turn_id={f.turn_id}, {', '.join(extra)}): {f.statement[:200]} "
                f"| quote: \"{f.quote[:140]}\""
            )

    return {
        "session": sess,
        "turns_count": len(turns),
        "human_interventions": human_interventions,
        "total_credits": total_credits,
        "peak_context_pct": round(peak_ctx, 1) if peak_ctx is not None else None,
        "valid_finding_ids": valid_finding_ids,
        "prompt_text": "\n".join(lines),
    }


def serialize_session_insight(row: SessionInsight) -> dict[str, Any]:
    return {
        "id": int(row.id),
        "session_id": int(row.session_id),
        "turns_analyzed": int(row.turns_analyzed or 0),
        "human_interventions": int(row.human_interventions or 0),
        "total_credits": round(float(row.total_credits or 0.0), 4),
        "peak_context_pct": row.peak_context_pct,
        "outcome": row.outcome,
        "session_summary": row.session_summary or "",
        "path_assessment": row.path_assessment or "",
        "confusion_and_loops": row.confusion_and_loops if isinstance(row.confusion_and_loops, list) else [],
        "human_guidance_summary": row.human_guidance_summary or "",
        "skills_assessment": row.skills_assessment if isinstance(row.skills_assessment, dict) else {},
        "steering_assessment": row.steering_assessment if isinstance(row.steering_assessment, dict) else {},
        "context_verdict": row.context_verdict if isinstance(row.context_verdict, dict) else {},
        "collated_findings": row.collated_findings if isinstance(row.collated_findings, list) else [],
        "model_id": row.model_id,
        "status": row.status,
        "error": row.error,
        "updated_at": row.updated_at.isoformat() if row.updated_at is not None else None,
    }


async def schedule_session_collation(
    db: AsyncSession,
    session_id: int,
    *,
    delay_seconds: int | None = None,
) -> int | None:
    """Schedule or slide forward a single debounced `collate_session` job for `session_id`."""
    delay = settings.SESSION_COLLATE_DEBOUNCE_SECONDS if delay_seconds is None else max(0, int(delay_seconds))
    target_time = datetime.now(UTC) + timedelta(seconds=delay)
    dkey = f"collate:{session_id}"
    existing = (
        await db.execute(select(Job).where(Job.dedupe_key == dkey, Job.status == "queued").limit(1))
    ).scalar_one_or_none()
    if existing is not None:
        existing.run_after = target_time
        await db.flush()
        return int(existing.id)
    return await enqueue(
        db,
        "collate_session",
        {"session_id": int(session_id)},
        dedupe_key=dkey,
        run_after=target_time,
    )


async def maybe_schedule_repo_synthesis(db: AsyncSession, repo_id: int) -> int | None:
    """Auto-enqueue Tier 3 `synthesize_repo` once enough newly collated sessions have accumulated."""
    latest_repo_insight = (
        await db.execute(
            select(RepoInsight)
            .where(RepoInsight.repo_id == repo_id, RepoInsight.status == "done")
            .order_by(desc(RepoInsight.created_at), desc(RepoInsight.id))
            .limit(1)
        )
    ).scalar_one_or_none()

    stmt = select(func.count()).select_from(SessionInsight).where(
        SessionInsight.repo_id == repo_id,
        SessionInsight.status == "done",
    )
    if latest_repo_insight is not None and latest_repo_insight.created_at is not None:
        stmt = stmt.where(SessionInsight.updated_at > latest_repo_insight.created_at)
        threshold = max(1, int(settings.REPO_SYNTHESIS_MIN_NEW_SESSIONS or 3))
    else:
        # First repo synthesis triggers automatically as soon as the first session finishes collating.
        threshold = 1

    new_collated = int((await db.execute(stmt)).scalar_one() or 0)
    if new_collated < threshold:
        return None

    return await enqueue(
        db,
        "synthesize_repo",
        {"repo_id": int(repo_id), "window_sessions": 30},
        dedupe_key=f"synth:{repo_id}",
        run_after=datetime.now(UTC) + timedelta(seconds=5),
    )


async def collate_session_in_session(
    db: AsyncSession,
    session_id: int,
    *,
    llm_client: LLMClient | None = None,
    auto_trigger_repo: bool = True,
) -> dict[str, Any]:
    """Run Tier 2 holistic session collation (with read-only MCP) and persist `SessionInsight`."""
    digest = await build_session_digest(db, session_id)
    if digest is None:
        return {"status": "missing", "session_id": session_id}
    sess: AgentSession = digest["session"]
    if digest["turns_count"] == 0:
        return {"status": "empty", "session_id": session_id}

    existing = (
        await db.execute(select(SessionInsight).where(SessionInsight.session_id == sess.id))
    ).scalar_one_or_none()

    if not settings.ANALYSIS_ENABLED:
        return {"status": "skipped", "reason": "ANALYSIS_ENABLED is false"}

    mcp_scope = MCPScope(
        repo_id=int(sess.repo_id),
        session_id=int(sess.id),
        max_calls=max(1, int(settings.MCP_MAX_CALLS_SESSION or 4)),
    )
    client = llm_client or get_llm_client()
    res = await run_structured_llm(
        system_prompt=_SESSION_COLLATION_SYSTEM_PROMPT,
        user_prompt=digest["prompt_text"],
        schema=SessionCollationOutput,
        purpose="session_collate",
        prompt_version=SESSION_COLLATION_PROMPT_VERSION,
        client=client,
        mcp_scope=mcp_scope,
    )

    await record_llm_runs(
        db,
        res.calls,
        scope="session",
        repo_id=int(sess.repo_id),
        session_id=int(sess.id),
    )

    if res.output is None:
        err = (res.error or "session collation LLM failed")[:500]
        log.warning("session %s collation failed: %s", sess.id, err)
        if existing is None:
            existing = SessionInsight(
                repo_id=sess.repo_id,
                session_id=sess.id,
                turns_analyzed=digest["turns_count"],
                human_interventions=digest["human_interventions"],
                total_credits=digest["total_credits"],
                peak_context_pct=digest["peak_context_pct"],
                outcome="unknown",
                status="failed",
                error=err,
            )
            db.add(existing)
        else:
            existing.status = "failed"
            existing.error = err
            existing.updated_at = datetime.now(UTC)
        await db.flush()
        return {"status": "failed", "error": err, "insight": serialize_session_insight(existing)}

    out: SessionCollationOutput = res.output
    valid_ids: set[int] = digest["valid_finding_ids"]

    collated_findings: list[dict[str, Any]] = []
    for cf in out.collated_findings[:15]:
        kept_ids = [fid for fid in cf.evidence_finding_ids if fid in valid_ids]
        collated_findings.append(
            sanitize_for_pg(
                {
                    "kind": cf.kind,
                    "title": cf.title.strip()[:140],
                    "statement": cf.statement.strip()[:300],
                    "evidence_finding_ids": kept_ids,
                }
            )
        )

    confusion_list = sanitize_for_pg([c.model_dump() for c in out.confusion_and_loops[:10]])
    skills_dict = sanitize_for_pg(out.skills_assessment.model_dump())
    steering_dict = sanitize_for_pg(out.steering_assessment.model_dump())
    ctx_dict = sanitize_for_pg(
        {
            **out.context_verdict.model_dump(),
            "peak_context_pct": digest["peak_context_pct"],
        }
    )

    if existing is None:
        existing = SessionInsight(repo_id=sess.repo_id, session_id=sess.id)
        db.add(existing)

    existing.turns_analyzed = digest["turns_count"]
    existing.human_interventions = digest["human_interventions"]
    existing.total_credits = digest["total_credits"]
    existing.peak_context_pct = digest["peak_context_pct"]
    existing.outcome = out.outcome
    existing.session_summary = sanitize_for_pg(out.session_summary.strip()[:700])
    existing.path_assessment = sanitize_for_pg(out.path_assessment.strip()[:600])
    existing.confusion_and_loops = confusion_list
    existing.human_guidance_summary = sanitize_for_pg(out.human_guidance_summary.strip()[:500])
    existing.skills_assessment = skills_dict
    existing.steering_assessment = steering_dict
    existing.context_verdict = ctx_dict
    existing.collated_findings = collated_findings
    existing.model_id = res.model
    existing.status = "done"
    existing.error = None
    existing.updated_at = datetime.now(UTC)
    await db.flush()

    repo_synth_job_id: int | None = None
    if auto_trigger_repo:
        repo_synth_job_id = await maybe_schedule_repo_synthesis(db, int(sess.repo_id))

    return {
        "status": "done",
        "insight": serialize_session_insight(existing),
        "repo_synthesis_job_id": repo_synth_job_id,
    }


async def collate_session_job(payload: dict[str, Any]) -> dict[str, Any]:
    """Worker job handler for `collate_session`."""
    session_id = int(payload["session_id"])
    async with session_scope() as db:
        return await collate_session_in_session(db, session_id, auto_trigger_repo=True)
