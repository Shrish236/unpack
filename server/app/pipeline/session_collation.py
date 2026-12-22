"""Tier 2 Automatic Single-Session Audit (3x signal, with read-only Unpack MCP drill-down).

Runs ONCE per session strictly AFTER all Tier 1 turns for the repository complete:
- What did the human start out with (Turn 1 prompt), how did prompts evolve/divert, and what was the final output?
- Was work repeated or did the session drift from its initial goal?
- Where did the agent loop, get stuck, or require manual human intervention?
- Efficiency & tooling audit: excessive/fruitless tools, searching before checking skills/steering,
  configured tools/MCPs/skills never used, and missing tools/MCPs/skills that would have helped.
- Existing steering/skill/MD file validation (reading real file contents via `@unpack_db` MCP).
- Session-level recommendations (higher confidence than Tier 1, stored in `SessionInsight`,
  NOT written to `RepoSuggestion` — Tier 3 handles cross-session must-do repo suggestions).
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import Field
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from unpack_core.kiro_transcript import sanitize_for_pg

from ..config import settings
from ..db import session_scope
from ..jobs.queue import enqueue
from ..llm.agent_config import MCPScope
from ..llm.client import LenientLLMModel, LLMClient, get_llm_client, run_structured_llm
from ..llm.usage_ledger import record_llm_runs
from ..models import AgentSession, Job, RepoInsight, SessionInsight, Turn, TurnFinding

log = logging.getLogger("unpack.session_collation")

SESSION_COLLATION_PROMPT_VERSION = 2


class SessionConfusionEvent(LenientLLMModel):
    turns: list[int] = Field(default_factory=list)
    description: str = Field(min_length=4, max_length=320)
    resolution: str = Field(default="", max_length=240)


class SessionEfficiencyAudit(LenientLLMModel):
    excessive_or_fruitless_tools: list[str] = Field(default_factory=list)
    explored_before_guidance: list[str] = Field(default_factory=list)
    unused_available_tools_or_mcps: list[str] = Field(default_factory=list)
    missing_tools_or_mcps: list[str] = Field(default_factory=list)
    repeated_work_notes: str = Field(default="", max_length=360)


class SessionSkillsAssessment(LenientLLMModel):
    skills_used: list[str] = Field(default_factory=list)
    skills_missed: list[str] = Field(default_factory=list)
    searched_before_skill: list[str] = Field(default_factory=list)
    notes: str = Field(default="", max_length=400)


class SessionSteeringAssessment(LenientLLMModel):
    steering_effective: list[str] = Field(default_factory=list)
    steering_ignored_or_noisy: list[str] = Field(default_factory=list)
    existing_files_to_edit: list[str] = Field(default_factory=list)
    notes: str = Field(default="", max_length=400)


class SessionContextVerdict(LenientLLMModel):
    helped: bool = True
    issues: list[str] = Field(default_factory=list)
    summary: str = Field(default="", max_length=400)


class SessionCollatedFinding(LenientLLMModel):
    kind: Literal["behaviour", "skill", "tool", "context", "efficiency", "friction"] = "behaviour"
    title: str = Field(min_length=4, max_length=140)
    statement: str = Field(min_length=4, max_length=300)
    evidence_finding_ids: list[int] = Field(default_factory=list)


class SessionRecommendation(LenientLLMModel):
    kind: Literal["steering", "skill", "mcp_or_tool", "repo_doc", "workflow"] = "steering"
    action: Literal["edit_existing", "prune_or_scope", "create_new"] = "edit_existing"
    target_path: str | None = None
    title: str = Field(min_length=4, max_length=140)
    recommendation: str = Field(min_length=4, max_length=360)


class SessionCollationOutput(LenientLLMModel):
    outcome: Literal["smooth", "course_corrected", "struggled", "looped", "diverted", "unknown"] = "unknown"
    initial_goal: str = Field(default="", max_length=320)
    final_outcome_achieved: str = Field(default="", max_length=360)
    goal_deviation_summary: str = Field(default="", max_length=400)
    session_summary: str = Field(default="", max_length=700)
    path_assessment: str = Field(default="", max_length=600)
    confusion_and_loops: list[SessionConfusionEvent] = Field(default_factory=list)
    human_guidance_summary: str = Field(default="", max_length=500)
    efficiency_audit: SessionEfficiencyAudit = Field(default_factory=SessionEfficiencyAudit)
    skills_assessment: SessionSkillsAssessment = Field(default_factory=SessionSkillsAssessment)
    steering_assessment: SessionSteeringAssessment = Field(default_factory=SessionSteeringAssessment)
    context_verdict: SessionContextVerdict = Field(default_factory=SessionContextVerdict)
    collated_findings: list[SessionCollatedFinding] = Field(default_factory=list)
    session_recommendations: list[SessionRecommendation] = Field(default_factory=list)


_SESSION_COLLATION_SYSTEM_PROMPT = """You are Unpack's Tier 2 holistic single-session auditor (signal weight = 3x).

You are given a compact overview of ONE complete AI coding session:
- Session identifiers (`repo_id`, `session_id`, `external_session_id`), turn count, total session credits, peak context, and human interventions.
- Initial Turn 1 prompt + a compact turn-by-turn timeline (`T1..TN`, each with `turn_id` and Tier 1 alignment/efficiency notes).
- Deterministic tool usage counts (`calls/errors`), configured MCP servers (used vs unused), and existing `.kiro/steering/*.md`, `.kiro/skills/*/SKILL.md`, and repo docs (`AGENTS.md`, `CLAUDE.md`, `README.md`).
- Grounded Tier 0 / Tier 1 findings (`[F#<id>]`).

Read-only `@unpack_db` MCP tools (`get_session_overview(session_id=...)`, `get_turn_detail(turn_id=...)`, `get_workspace_config(path=...)`, `search_repo_findings`) are available on demand — call them ONLY when you need to inspect a specific turn or read an EXISTING steering/skill/doc file before recommending changes so we conserve credits.

Your job for this complete session:
1. GOAL -> ARC -> FINAL OUTPUT (`initial_goal`, `final_outcome_achieved`, `goal_deviation_summary`, `session_summary`, `outcome`):
   - What did the user start out asking for? How did prompts evolve or divert? Was the goal achieved? Was work repeated?
2. PATH, LOOPS & HUMAN INTERVENTION (`path_assessment`, `confusion_and_loops`, `human_guidance_summary`):
   - Where did the agent loop, get stuck, or take a wrong path, and how many times did a human have to step in?
3. EFFICIENCY & TOOLING AUDIT (`efficiency_audit`):
   - Identify excessive or fruitless tool calls (many calls with no useful output), searching/guessing BEFORE consulting an existing skill or steering file, configured tools/MCPs that were NEVER used even though they fit the task (`unused_available_tools_or_mcps`), and manual work that a missing MCP tool or skill would have solved (`missing_tools_or_mcps`).
   - Do NOT complain about harmless one-off tool failures that recovered immediately.
4. SKILLS & EXISTING STEERING VALIDATION (`skills_assessment`, `steering_assessment`, `context_verdict`):
   - Check which existing steering files and skills were actually loaded/used vs missed/ignored, and whether the agent searched the repo before consulting a relevant skill.
   - Before suggesting any file change, inspect existing steering/skill/doc files via `get_workspace_config(path=...)` and list existing files that need edits in `existing_files_to_edit`.
5. COLLATED FINDINGS & SESSION RECOMMENDATIONS (`collated_findings`, `session_recommendations`):
   - Deduplicate root-cause findings referencing real `[F#<id>]` IDs. Never invent finding IDs.
   - In `session_recommendations`, prefer `action="edit_existing"` or `action="prune_or_scope"` on an existing repo file over `action="create_new"`.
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
    """Build a compact, overload-free digest of one session + Tier 1 evaluations + existing workspace inventory."""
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
    tool_usage: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    mcp_used: dict[str, int] = defaultdict(int)

    for t in turns:
        t0 = t.tier0_signals if isinstance(t.tier0_signals, dict) else {}
        ctx = t0.get("context_usage_pct")
        if isinstance(ctx, (int, float)):
            peak_ctx = max(peak_ctx, float(ctx)) if peak_ctx is not None else float(ctx)
        compactions += int(t0.get("compaction_count") or 0)
        for st in (t.steering_loaded or []):
            steering_counts[str(st)] = steering_counts.get(str(st), 0) + 1
        parsed = t.parsed if isinstance(t.parsed, dict) else {}
        for tc in (parsed.get("tool_calls") or []):
            if not isinstance(tc, dict):
                continue
            tname = str(tc.get("tool_name") or tc.get("name") or "unknown")
            tool_usage[tname][0] += 1
            if tc.get("is_error") or tc.get("status") in ("error", "failed", "denied"):
                tool_usage[tname][1] += 1
            if tc.get("is_mcp") and tc.get("mcp_server"):
                mcp_used[str(tc["mcp_server"]).lower()] += 1

    human_interventions = _count_human_interventions(turns, findings)
    valid_finding_ids = {int(f.id) for f in findings}
    initial_prompt = (turns[0].prompt or "").strip()[:400] if turns else ""

    lines: list[str] = [
        f"## SESSION: {sess.title or sess.external_session_id}",
        f"Identifiers (for @unpack_db MCP queries): repo_id={sess.repo_id}, session_id={sess.id}, external_session_id={sess.external_session_id}",
        (
            f"Stats: turns={len(turns)}, session_credits={total_credits:.2f}, tools={total_tools} (failed={failed_tools}), "
            f"human_interventions={human_interventions}, "
            f"peak_context={f'{peak_ctx:.1f}%' if peak_ctx is not None else 'n/a'}, compactions={compactions}"
        ),
    ]
    if initial_prompt:
        lines.append(f"Initial Turn 1 prompt: \"{initial_prompt}\"")
    rs = sess.running_state if isinstance(sess.running_state, dict) else {}
    if rs.get("goal"):
        lines.append(f"Tracked goal: {str(rs['goal'])[:260]}")
    if rs.get("summary"):
        lines.append(f"Rolling summary: {str(rs['summary'])[:400]}")

    snap = sess.workspace_snapshot if isinstance(sess.workspace_snapshot, dict) else {}
    steering_cfg = snap.get("steering") or []
    skills_cfg = snap.get("skills") or []
    repo_docs = snap.get("repo_docs") or []
    mcp_cfg = snap.get("mcp_servers") or []

    lines.append("\n## EXISTING WORKSPACE STEERING, SKILLS, DOCS & MCP SERVERS (inspect full file via `get_workspace_config(path=...)`)")
    if steering_cfg:
        for st in steering_cfg[:15]:
            if isinstance(st, dict):
                p = str(st.get("path") or "")
                lines.append(
                    f"- steering {p} (inclusion={st.get('inclusion', 'always')}, loaded_in_turns={steering_counts.get(p, 0)}/{len(turns)})"
                )
    else:
        lines.append("- (no steering files)")
    if repo_docs:
        lines.append(
            "- repo_docs: " + ", ".join(str(d.get("path") or "") for d in repo_docs[:8] if isinstance(d, dict))
        )
    if skills_cfg:
        for sk in skills_cfg[:15]:
            if isinstance(sk, dict):
                lines.append(f"- skill:{sk.get('name')} ({sk.get('path') or ''}) — {str(sk.get('description') or '')[:120]}")
    else:
        lines.append("- (no workspace skills)")

    if tool_usage:
        top_tools = ", ".join(
            f"{tn}({c} calls/{e} err)"
            for tn, (c, e) in sorted(tool_usage.items(), key=lambda kv: (-kv[1][0], kv[0]))[:12]
        )
        lines.append(f"- tools invoked in session: {top_tools}")

    unused_mcps = []
    used_mcps = []
    for m in mcp_cfg[:20]:
        if not isinstance(m, dict) or m.get("disabled") or not m.get("name"):
            continue
        mname = str(m["name"])
        cnt = mcp_used.get(mname.lower(), 0)
        if cnt > 0:
            used_mcps.append(f"{mname}({cnt} calls)")
        else:
            unused_mcps.append(mname)
    if used_mcps:
        lines.append(f"- configured MCPs used: {', '.join(used_mcps)}")
    if unused_mcps:
        lines.append(f"- configured MCPs NEVER used in this session: {', '.join(unused_mcps)}")

    lines.append(f"\n## TURN TIMELINE & TIER 1 EVALUATIONS ({len(turns)} turns — use MCP `get_turn_detail(turn_id)` for full details)")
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
        te = t0.get("turn_evaluation") if isinstance(t0.get("turn_evaluation"), dict) else None
        if te:
            bits.append(f"align={te.get('alignment', '?')}")
            bits.append(f"eff={te.get('efficiency', '?')}")
        if edited:
            bits.append(f"edited=[{','.join(edited)}]")
        if flags:
            bits.append(f"flags=[{','.join(flags[:5])}]")
        lines.append(f"- {' | '.join(bits)} :: \"{prompt_snip}\"")
        if te:
            if te.get("outcome_achieved"):
                lines.append(f"    achieved: {str(te['outcome_achieved'])[:180]}")
            if te.get("deviation_reason"):
                lines.append(f"    deviation: {str(te['deviation_reason'])[:180]}")
            if te.get("wasted_effort_notes"):
                lines.append(f"    waste: {str(te['wasted_effort_notes'])[:180]}")
            missed_st = te.get("steering_missed_or_ignored") or []
            missed_sk = te.get("skills_missed") or []
            if missed_st or missed_sk:
                lines.append(
                    f"    missed: steering={missed_st[:4]} skills={missed_sk[:4]}"
                )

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
        "initial_goal": row.initial_goal or "",
        "final_outcome_achieved": row.final_outcome_achieved or "",
        "goal_deviation_summary": row.goal_deviation_summary or "",
        "session_summary": row.session_summary or "",
        "path_assessment": row.path_assessment or "",
        "confusion_and_loops": row.confusion_and_loops if isinstance(row.confusion_and_loops, list) else [],
        "human_guidance_summary": row.human_guidance_summary or "",
        "efficiency_audit": row.efficiency_audit if isinstance(row.efficiency_audit, dict) else {},
        "skills_assessment": row.skills_assessment if isinstance(row.skills_assessment, dict) else {},
        "steering_assessment": row.steering_assessment if isinstance(row.steering_assessment, dict) else {},
        "context_verdict": row.context_verdict if isinstance(row.context_verdict, dict) else {},
        "collated_findings": row.collated_findings if isinstance(row.collated_findings, list) else [],
        "session_recommendations": (
            row.session_recommendations if isinstance(row.session_recommendations, list) else []
        ),
        "model_id": row.model_id,
        "status": row.status,
        "error": row.error,
        "updated_at": row.updated_at.isoformat() if row.updated_at is not None else None,
    }


async def repo_pending_turns_count(db: AsyncSession, repo_id: int) -> int:
    """Count Tier 1 turns in `repo_id` still queued or running."""
    cnt = (
        await db.execute(
            select(func.count())
            .select_from(Turn)
            .where(Turn.repo_id == repo_id, Turn.status.in_(["queued", "running"]))
        )
    ).scalar_one()
    return int(cnt or 0)


async def repo_pending_collations_count(
    db: AsyncSession,
    repo_id: int,
    *,
    exclude_session_id: int | None = None,
) -> int:
    """Count Tier 2 `collate_session` jobs for `repo_id` still queued or running."""
    repo_sids = {
        int(sid)
        for sid in (
            await db.execute(select(AgentSession.id).where(AgentSession.repo_id == repo_id))
        ).scalars().all()
    }
    if exclude_session_id is not None:
        repo_sids.discard(int(exclude_session_id))
    if not repo_sids:
        return 0
    job_payloads = (
        await db.execute(
            select(Job.payload).where(
                Job.type == "collate_session",
                Job.status.in_(["queued", "running"]),
            )
        )
    ).scalars().all()
    pending = 0
    for p in job_payloads:
        if not isinstance(p, dict):
            continue
        try:
            sid = int(p.get("session_id") or -1)
        except (TypeError, ValueError):
            continue
        if sid in repo_sids:
            pending += 1
    return pending


async def schedule_session_collation(
    db: AsyncSession,
    session_id: int,
    *,
    delay_seconds: int | None = None,
) -> int | None:
    """Schedule or slide forward a single debounced `collate_session` job for `session_id`.

    For live ongoing sessions (recent `last_activity_at`), slides forward by
    `SESSION_COLLATE_DEBOUNCE_SECONDS`. For already-completed historical sessions (e.g. during
    `unpack kiro refresh`), uses a short 2s delay so Tier 2 runs promptly once Tier 1 finishes.
    """
    if delay_seconds is not None:
        delay = max(0, int(delay_seconds))
    else:
        debounce = max(0, int(settings.SESSION_COLLATE_DEBOUNCE_SECONDS or 120))
        sess = await db.get(AgentSession, session_id)
        last_act = sess.last_activity_at if sess is not None else None
        if last_act is not None:
            if last_act.tzinfo is None:
                last_act = last_act.replace(tzinfo=UTC)
            age_s = (datetime.now(UTC) - last_act).total_seconds()
            delay = 2 if age_s > debounce else debounce
        else:
            delay = 2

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


async def maybe_schedule_repo_synthesis(
    db: AsyncSession,
    repo_id: int,
    *,
    just_collated_session_id: int | None = None,
) -> int | None:
    """Auto-enqueue Tier 3 `synthesize_repo` ONLY once all Tier 1 turns and Tier 2 collations for `repo_id` are done."""
    if await repo_pending_turns_count(db, repo_id) > 0:
        return None
    if await repo_pending_collations_count(db, repo_id, exclude_session_id=just_collated_session_id) > 0:
        return None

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
        # First repo synthesis triggers automatically as soon as all sessions finish collating.
        threshold = 1

    new_collated = int((await db.execute(stmt)).scalar_one() or 0)
    if new_collated < threshold:
        return None

    return await enqueue(
        db,
        "synthesize_repo",
        {"repo_id": int(repo_id), "window_sessions": 30},
        dedupe_key=f"synth:{repo_id}",
        run_after=datetime.now(UTC) + timedelta(seconds=2),
    )


async def collate_session_in_session(
    db: AsyncSession,
    session_id: int,
    *,
    llm_client: LLMClient | None = None,
    auto_trigger_repo: bool = True,
    respect_barrier: bool = False,
) -> dict[str, Any]:
    """Run Tier 2 holistic session audit (with read-only MCP) and persist `SessionInsight`."""
    digest = await build_session_digest(db, session_id)
    if digest is None:
        return {"status": "missing", "session_id": session_id}
    sess: AgentSession = digest["session"]
    if digest["turns_count"] == 0:
        return {"status": "empty", "session_id": session_id}

    if respect_barrier:
        pending_turns = await repo_pending_turns_count(db, int(sess.repo_id))
        if pending_turns > 0:
            return {
                "status": "deferred",
                "retry_after": 10,
                "reason": f"waiting for {pending_turns} Tier 1 turn(s) in repo {sess.repo_id}",
            }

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
        repo_synth_job_id: int | None = None
        if auto_trigger_repo:
            repo_synth_job_id = await maybe_schedule_repo_synthesis(
                db, int(sess.repo_id), just_collated_session_id=int(sess.id)
            )
        return {
            "status": "failed",
            "error": err,
            "insight": serialize_session_insight(existing),
            "repo_synthesis_job_id": repo_synth_job_id,
        }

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

    session_recs = sanitize_for_pg([r.model_dump() for r in out.session_recommendations[:10]])
    confusion_list = sanitize_for_pg([c.model_dump() for c in out.confusion_and_loops[:10]])
    efficiency_dict = sanitize_for_pg(out.efficiency_audit.model_dump())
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
    existing.initial_goal = sanitize_for_pg(out.initial_goal.strip()[:320])
    existing.final_outcome_achieved = sanitize_for_pg(out.final_outcome_achieved.strip()[:360])
    existing.goal_deviation_summary = sanitize_for_pg(out.goal_deviation_summary.strip()[:400])
    existing.session_summary = sanitize_for_pg(out.session_summary.strip()[:700])
    existing.path_assessment = sanitize_for_pg(out.path_assessment.strip()[:600])
    existing.confusion_and_loops = confusion_list
    existing.human_guidance_summary = sanitize_for_pg(out.human_guidance_summary.strip()[:500])
    existing.efficiency_audit = efficiency_dict
    existing.skills_assessment = skills_dict
    existing.steering_assessment = steering_dict
    existing.context_verdict = ctx_dict
    existing.collated_findings = collated_findings
    existing.session_recommendations = session_recs
    existing.model_id = res.model
    existing.status = "done"
    existing.error = None
    existing.updated_at = datetime.now(UTC)
    await db.flush()

    # Clear any redundant queued collate job for this session (e.g. if triggered manually inline).
    queued_jobs = (
        await db.execute(
            select(Job).where(Job.dedupe_key == f"collate:{sess.id}", Job.status == "queued")
        )
    ).scalars().all()
    for qj in queued_jobs:
        qj.status = "done"
        qj.dedupe_key = None
        qj.locked_at = None
    await db.flush()

    repo_synth_job_id = None
    if auto_trigger_repo:
        repo_synth_job_id = await maybe_schedule_repo_synthesis(
            db,
            int(sess.repo_id),
            just_collated_session_id=int(sess.id),
        )

    return {
        "status": "done",
        "insight": serialize_session_insight(existing),
        "repo_synthesis_job_id": repo_synth_job_id,
    }


async def collate_session_job(payload: dict[str, Any]) -> dict[str, Any]:
    """Worker job handler for `collate_session` (strictly waits for repo Tier 1 turns to finish)."""
    session_id = int(payload["session_id"])
    async with session_scope() as db:
        return await collate_session_in_session(
            db,
            session_id,
            auto_trigger_repo=True,
            respect_barrier=True,
        )
