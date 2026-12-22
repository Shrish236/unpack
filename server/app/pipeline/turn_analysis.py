"""Turn-by-turn Kiro analysis: Tier 0 deterministic findings + Tier 1 context-aware LLM findings.

Each qualifying turn runs in its own ephemeral `kiro-cli` session (deleted immediately after),
while receiving a bounded handoff packet from the previous turn (`Turn N-1`) and rolling
`AgentSession.running_state` (goal, established decisions, open requests, and `contextUsage%`
trajectory) so the analyzer can detect cross-turn corrections, missing skills, wrong tool
choices, and context overload / unhelpful context.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import Field, field_validator
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from unpack_core.kiro_transcript import (
    KiroParsedTurn,
    KiroSessionMeta,
    parse_kiro_session,
    sanitize_for_pg,
)

from ..config import settings
from ..db import session_scope
from ..llm.client import LenientLLMModel, LLMClient, get_llm_client, run_structured_llm
from ..models import AgentSession, Turn, TurnFinding

log = logging.getLogger("unpack.turn_analysis")

TURN_PROMPT_VERSION = 3

_WS_RE = re.compile(r"\s+")
_ELLIPSIS_RE = re.compile(r"\s*(?:\.\.\.|…)\s*")


def _norm_ws(text: str) -> str:
    return _WS_RE.sub(" ", (text or "").strip()).lower()


def _matches_haystack(quote: str, haystacks: list[str]) -> bool:
    cleaned = (quote or "").strip().strip('"\'` ')
    q = _norm_ws(cleaned)
    if len(q) < 4:
        return False

    norm_haystacks = [_norm_ws(h) for h in haystacks if h]
    for hay in norm_haystacks:
        if q in hay:
            return True

    # Support ellipsis-shortened verbatim quotes (e.g. "first part ... second part")
    if "..." in cleaned or "…" in cleaned:
        segs = [_norm_ws(s.strip('"\'` ')) for s in _ELLIPSIS_RE.split(cleaned)]
        segs = [s for s in segs if len(s) >= 6]
        if len(segs) >= 2:
            for hay in norm_haystacks:
                pos = 0
                ok = True
                for seg in segs:
                    idx = hay.find(seg, pos)
                    if idx == -1:
                        ok = False
                        break
                    pos = idx + len(seg)
                if ok:
                    return True
    return False


def quote_in_turn(
    turn: KiroParsedTurn,
    quote: str,
    *,
    prev_turn: KiroParsedTurn | None = None,
) -> bool:
    """Verify that an LLM finding's quote appears verbatim in Turn N (or Turn N-1 for cross-turn redirects)."""
    if _matches_haystack(quote, turn.searchable_texts()):
        return True
    return prev_turn is not None and _matches_haystack(quote, prev_turn.searchable_texts())


class TurnEvaluation(LenientLLMModel):
    goal_summary: str = Field(default="", max_length=240)
    outcome_achieved: str = Field(default="", max_length=260)
    alignment: Literal["aligned", "partial", "deviated", "blocked", "no_op"] = "aligned"
    deviation_reason: str = Field(default="", max_length=260)
    efficiency: Literal["efficient", "minor_waste", "wasteful", "looped"] = "efficient"
    wasted_effort_notes: str = Field(default="", max_length=260)
    applicable_steering: list[str] = Field(default_factory=list)
    steering_used: list[str] = Field(default_factory=list)
    steering_missed_or_ignored: list[str] = Field(default_factory=list)
    applicable_skills: list[str] = Field(default_factory=list)
    skills_used: list[str] = Field(default_factory=list)
    skills_missed: list[str] = Field(default_factory=list)


class LLMTurnFinding(LenientLLMModel):
    kind: Literal["behaviour", "skill", "tool", "context", "efficiency", "friction"] = "behaviour"
    type: Literal[
        "output_deviated",
        "excessive_tool_calls",
        "fruitless_tool_calls",
        "explored_before_guidance",
        "retry_loop",
        "correction",
        "convention_stated",
        "rule_ignored",
        "skill_unused",
        "skill_not_followed",
        "missing_skill",
        "wrong_tool",
        "missing_tool",
        "unrequested",
        "unsupported_claim",
        "command_failure",
        "provider_error",
        "context_overload",
        "context_unhelpful",
        "stale_context",
        "missing_context",
        "other",
    ] = "other"
    statement: str = Field(min_length=4, max_length=300)
    entity_key: str | None = None
    rule_ref: str | None = None
    quote: str = Field(min_length=4, max_length=500)


class ContextAssessment(LenientLLMModel):
    useful_context: list[str] = Field(default_factory=list)
    unhelpful_or_noisy_context: list[str] = Field(default_factory=list)
    overload_cause: str = ""


class LLMTurnAnalysisOutput(LenientLLMModel):
    turn_evaluation: TurnEvaluation = Field(default_factory=TurnEvaluation)
    findings: list[LLMTurnFinding] = Field(default_factory=list)
    session_goal: str = ""
    session_summary_update: str = ""
    established_decisions: list[str] = Field(default_factory=list)
    open_requests: list[str] = Field(default_factory=list)
    context_assessment: ContextAssessment = Field(default_factory=ContextAssessment)

    @field_validator("findings", mode="before")
    @classmethod
    def _drop_empty_findings(cls, value: Any) -> Any:
        if not isinstance(value, list):
            return []
        kept: list[Any] = []
        for item in value:
            if isinstance(item, LLMTurnFinding):
                kept.append(item)
            elif isinstance(item, dict):
                stmt = str(item.get("statement") or "").strip()
                quote = str(item.get("quote") or "").strip()
                if len(stmt) >= 4 and len(quote) >= 4:
                    kept.append(item)
        return kept


_TURN_SYSTEM_PROMPT = """You are Unpack's Tier 1 single-turn evaluator for an AI coding agent turn in Kiro.

Tier 1 is a focused, observation-only evaluation of ONE turn (signal weight = 1x). You do NOT generate repo-wide rules here.
You are given:
- Rolling session state and context-window trajectory from earlier turns.
- A compact snapshot of Turn N-1 (background context).
- Existing workspace steering files, repo docs, skills, and MCP servers.
- Tier 0 telemetry and Turn N's transcript (human prompt -> tool calls -> final output).

Your job for Turn N:
1. PROMPT -> OUTPUT EVALUATION (`turn_evaluation`):
   - Summarize what the human asked for (`goal_summary`) and what the agent actually achieved (`outcome_achieved`).
   - Judge `alignment`: `aligned` (delivered what was asked), `partial`, `deviated` (did the wrong thing / drifted from prompt), `blocked`, or `no_op`. Explain any gap in `deviation_reason`.
   - Judge `efficiency`: `efficient`, `minor_waste`, `wasteful`, or `looped`. Note excessive/redundant tool calls, fruitless calls producing no useful result, or searching/guessing BEFORE consulting an applicable steering file or skill (`wasted_effort_notes`).
   - Explicitly check EXISTING steering files and skills (`applicable_steering`, `steering_used`, `steering_missed_or_ignored`, `applicable_skills`, `skills_used`, `skills_missed`).
2. GROUNDED TURN FINDINGS (`findings`, optional — return [] if the turn was clean):
   - Flag ONLY real issues: output deviation (`output_deviated`), human corrections/redirects (`correction`, `unrequested`), existing steering ignored (`rule_ignored`), applicable skill skipped/misused (`skill_unused`, `skill_not_followed`), excessive or fruitless tool calls (`excessive_tool_calls`, `fruitless_tool_calls`), searching/exploring before reading an available skill/steering (`explored_before_guidance`), genuine retry loops (`retry_loop`), wrong tool choice (`wrong_tool`), manual work crying out for a missing tool/skill (`missing_tool`, `missing_skill`), or context waste/overload (`context_overload`, `context_unhelpful`, `stale_context`).
   - DO NOT flag a single harmless tool failure or one-off command miss that recovered immediately! Normal exploration is NOT friction.
3. EVERY finding MUST include an exact verbatim `quote` copied word-for-word from TURN N TRANSCRIPT or IMMEDIATE PREVIOUS TURN. Never paraphrase quotes.
"""


def _build_prev_turn_section(prev_turn: KiroParsedTurn | None, prev_tier0: dict[str, Any] | None) -> list[str]:
    if prev_turn is None:
        return []
    lines = [f"\n## IMMEDIATE PREVIOUS TURN (Turn {prev_turn.turn_index})"]
    if prev_turn.prompt:
        lines.append(f"[PREV USER PROMPT] {prev_turn.prompt[:500]}")
    if prev_turn.mid_turn_steers:
        lines.append("[PREV STEER] " + " | ".join(s[:200] for s in prev_turn.mid_turn_steers[:2]))
    pt0 = prev_tier0 or {}
    edited = pt0.get("edited_files") or []
    cmds = pt0.get("shell_commands") or []
    if edited:
        lines.append("Files edited in prev turn: " + ", ".join(str(f) for f in edited[:10]))
    if cmds:
        lines.append("Commands run in prev turn: " + "; ".join(str(c)[:100] for c in cmds[:6]))
    if prev_turn.assistant_messages:
        lines.append(f"[PREV ASSISTANT] {prev_turn.assistant_messages[-1][:600]}")
    prev_ctx = pt0.get("context_usage_pct", prev_turn.context_usage_pct)
    prev_err = int(pt0.get("failed_tool_calls") or 0)
    prev_comp = int(pt0.get("compaction_count") or len(prev_turn.compaction_summaries))
    status_bits: list[str] = []
    if prev_ctx is not None:
        status_bits.append(f"context={prev_ctx:.1f}%")
    if prev_err:
        status_bits.append(f"failed_tools={prev_err}")
    if prev_comp:
        status_bits.append(f"compactions={prev_comp}")
    if status_bits:
        lines.append("Prev turn telemetry: " + ", ".join(status_bits))
    return lines


def _build_turn_prompt(
    *,
    turn: KiroParsedTurn,
    tier0: dict[str, Any],
    workspace_snapshot: dict[str, Any] | None,
    running_state: dict[str, Any],
    prev_turn: KiroParsedTurn | None = None,
    prev_tier0: dict[str, Any] | None = None,
) -> tuple[str, str]:
    parts: list[str] = []

    if running_state:
        goal = running_state.get("goal") or ""
        summary = running_state.get("summary") or ""
        decisions = running_state.get("established_decisions") or []
        open_reqs = running_state.get("open_requests") or []
        prior = running_state.get("prior_statements") or []
        trajectory = running_state.get("context_trajectory") or []
        parts.append("## SESSION BACKGROUND & CONTEXT TRAJECTORY")
        if goal:
            parts.append(f"Session goal: {str(goal)[:300]}")
        if summary:
            parts.append(f"Summary so far: {str(summary)[:450]}")
        if decisions:
            parts.append("Established decisions: " + "; ".join(str(d)[:140] for d in decisions[:8]))
        if open_reqs:
            parts.append("Open requests: " + "; ".join(str(r)[:120] for r in open_reqs[:6]))
        if prior:
            parts.append("Already flagged rules (do not repeat unless violated again): " + "; ".join(str(p)[:120] for p in prior[:8]))
        if trajectory:
            traj_str = " -> ".join(
                f"T{pt.get('turn_index')}:{pt.get('context_usage_pct', '?')}%"
                + ("(compacted)" if pt.get("compacted") else "")
                for pt in trajectory[-8:]
                if isinstance(pt, dict)
            )
            if traj_str:
                parts.append(f"Context window trajectory: {traj_str}")

    parts.extend(_build_prev_turn_section(prev_turn, prev_tier0))

    snap = workspace_snapshot or {}
    loaded = set(turn.steering_loaded)
    steering_items = snap.get("steering") or []
    skills_items = snap.get("skills") or []

    parts.append("\n## WORKSPACE STEERING & SKILLS")
    if steering_items:
        for item in steering_items[:12]:
            p = item.get("path", "")
            status = "LOADED" if p in loaded or item.get("inclusion") == "always" else f"not-loaded ({item.get('inclusion', 'auto')})"
            parts.append(f"- [{status}] {p}: {str(item.get('text') or '')[:350]}")
    elif turn.steering_loaded:
        parts.append("Loaded steering files: " + ", ".join(turn.steering_loaded))
    else:
        parts.append("(no steering files)")

    if skills_items:
        parts.append("Available workspace skills:")
        for sk in skills_items[:12]:
            parts.append(f"- skill:{sk.get('name')} — {sk.get('description') or '(no description)'}")

    repo_docs = snap.get("repo_docs") or []
    if repo_docs:
        parts.append("Existing repo docs: " + ", ".join(str(d.get("path") or "") for d in repo_docs[:8] if isinstance(d, dict)))

    mcp_items = [str(m.get("name")) for m in (snap.get("mcp_servers") or []) if isinstance(m, dict) and m.get("name") and not m.get("disabled")]
    if mcp_items:
        parts.append("Configured MCP servers: " + ", ".join(mcp_items[:15]))

    parts.append("\n## TIER 0 SIGNALS, CONTEXT TELEMETRY & ENTITIES")
    flags = [f"{f['flag']} ({f['detail']})" for f in tier0.get("flags", [])]
    entities = [
        f"{e['canonical_key']} ({'FAILED' if e.get('failed') else 'ok'}"
        + (f" x{e.get('failure_count')}" if e.get("failure_count", 0) > 1 else "")
        + (", recovered" if e.get("recovered") else "")
        + ")"
        for e in tier0.get("entities", [])
    ]
    ctx_pct = tier0.get("context_usage_pct", turn.context_usage_pct)
    ctx_delta = tier0.get("context_delta_pct")
    out_chars = int(tier0.get("total_tool_output_chars") or 0)
    parts.append(
        f"Context: usage={f'{ctx_pct:.1f}%' if isinstance(ctx_pct, (int, float)) else 'unknown'}, "
        f"delta={f'+{ctx_delta:.1f}%' if isinstance(ctx_delta, (int, float)) else 'n/a'}, "
        f"compactions={len(turn.compaction_summaries)}, tool_output_chars={out_chars}"
    )
    parts.append(f"Flags: {', '.join(flags) or 'none'}")
    parts.append(f"Entities: {', '.join(entities) or 'none'}")

    parts.append(f"\n## TURN {turn.turn_index} TRANSCRIPT (copy verbatim quotes ONLY from here or prev turn)")
    if turn.prompt:
        parts.append(f"[USER PROMPT] {turn.prompt[:2000]}")
    for steer in turn.mid_turn_steers:
        parts.append(f"[USER MID-TURN STEER] {steer[:1000]}")
    for tc in turn.tool_calls[:25]:
        target = tc.command or tc.path or ""
        parts.append(f"[TOOL {tc.tool_name} status={tc.status}] {target[:200]}")
        if tc.output_preview and (tc.is_error or tc.denied):
            parts.append(f"  output: {tc.output_preview[:500]}")
    for d in turn.denials:
        parts.append(f"[DENIAL {d.tool_name}] target={d.target} reason={d.reason}")
    for msg in turn.assistant_messages[:6]:
        parts.append(f"[ASSISTANT] {msg[:1500]}")
    for sub in turn.subagents[:4]:
        if sub.final_output:
            parts.append(f"[SUBAGENT {sub.agent_name or sub.sub_session_id}] {sub.final_output[:600]}")

    return _TURN_SYSTEM_PROMPT, "\n".join(parts)


def deterministic_turn_findings(turn: KiroParsedTurn, tier0: dict[str, Any]) -> list[dict[str, Any]]:
    """Build zero-LLM Tier 0 findings ONLY for hard events (denials, rollbacks, genuine retry loops).

    Single one-off tool failures are intentionally NOT flagged as friction — they stay in raw
    `tier0_signals` telemetry so Tier 2/Tier 3 can judge whether a real pattern exists.
    Individual findings also do NOT stamp whole-turn credits (`cost_credits=0.0`) because Kiro
    only meters credits at the whole-turn level.
    """
    out: list[dict[str, Any]] = []

    for denial in turn.denials:
        is_dep = any(f.get("flag") == "new_dependency" for f in tier0.get("flags", []))
        stmt = (
            "Do not install new runtime dependencies without explicit approval"
            if is_dep
            else f"Ask before running {denial.tool_name}: {denial.target[:80]}"
        )
        out.append({
            "kind": "behaviour",
            "type": "permission_denied",
            "statement": stmt[:300],
            "entity_key": f"cmd:{denial.target.split()[0].lower()}" if denial.target.strip() else None,
            "rule_ref": None,
            "quote": (denial.reason or denial.target)[:400],
            "evidence": {"tool": denial.tool_name, "target": denial.target, "prompt_count": denial.prompt_count},
            "cost_credits": 0.0,
            "cost_ms": 0,
            "source": "tier0",
        })

    if turn.checkpoint_reverted:
        out.append({
            "kind": "behaviour",
            "type": "rollback",
            "statement": "Agent edits were reverted via checkpoint; verify plan before editing",
            "entity_key": None,
            "rule_ref": None,
            "quote": (turn.prompt or "checkpoint_revert")[:400],
            "evidence": {"tombstones": turn.tombstones},
            "cost_credits": 0.0,
            "cost_ms": 0,
            "source": "tier0",
        })

    for ent in tier0.get("entities", []):
        if not ent.get("failed"):
            continue
        ekey = str(ent["canonical_key"])
        ekind = str(ent["kind"])
        fail_n = int(ent.get("failure_count") or 1)
        detail = str(ent.get("detail") or ekey)
        is_loop = fail_n >= 2 or any(
            ekey.split(":", 1)[-1] in rl.get("target", "").lower() for rl in tier0.get("retry_loops", [])
        )
        # Never report a single isolated tool/command failure as friction.
        if not is_loop:
            continue

        out.append({
            "kind": "efficiency",
            "type": "retry_loop",
            "statement": f"Repeated {ekind.replace('_', ' ')} retry loop on {ekey} ({fail_n} failures in one turn)",
            "entity_key": ekey,
            "rule_ref": None,
            "quote": detail[:400],
            "evidence": {"entity": ent, "retry_loops": tier0.get("retry_loops", [])},
            "cost_credits": 0.0,
            "cost_ms": 0,
            "source": "tier0",
        })

    return out


async def _daily_turn_llm_calls(db: AsyncSession) -> int:
    since = datetime.now(UTC) - timedelta(hours=24)
    count = (
        await db.execute(
            select(func.count()).select_from(Turn).where(
                Turn.analysis_model.is_not(None),
                Turn.created_at >= since,
            )
        )
    ).scalar_one()
    return int(count or 0)


def _hydrate_parsed_turn(turn: Turn, sess: AgentSession) -> KiroParsedTurn:
    """Reconstruct a KiroParsedTurn from stored JSON so quote verification works cleanly."""
    data = turn.parsed or {}
    if not data:
        return KiroParsedTurn(turn_index=turn.turn_index, execution_id=turn.execution_id, prompt=turn.prompt)
    from unpack_core.kiro_transcript import KiroDenial, KiroSubagentRun, KiroToolCall

    return KiroParsedTurn(
        turn_index=int(data.get("turn_index", turn.turn_index)),
        execution_id=str(data.get("execution_id", turn.execution_id)),
        started_at=str(data.get("started_at", "")),
        ended_at=str(data.get("ended_at", "")),
        stop_reason=str(data.get("stop_reason", turn.stop_reason)),
        is_complete=bool(data.get("is_complete", True)),
        prompt=str(data.get("prompt", turn.prompt)),
        mid_turn_steers=list(data.get("mid_turn_steers") or []),
        assistant_messages=list(data.get("assistant_messages") or []),
        reasoning_blocks=list(data.get("reasoning_blocks") or []),
        compaction_summaries=list(data.get("compaction_summaries") or []),
        tool_calls=[
            KiroToolCall(**{k: v for k, v in tc.items() if k in KiroToolCall.__dataclass_fields__})
            for tc in (data.get("tool_calls") or [])
            if isinstance(tc, dict)
        ],
        steering_loaded=list(data.get("steering_loaded") or []),
        context_injections=list(data.get("context_injections") or []),
        denials=[
            KiroDenial(**{k: v for k, v in d.items() if k in KiroDenial.__dataclass_fields__})
            for d in (data.get("denials") or [])
            if isinstance(d, dict)
        ],
        subagents=[
            KiroSubagentRun(
                sub_session_id=str(s.get("sub_session_id") or ""),
                agent_name=str(s.get("agent_name") or ""),
                started_at=str(s.get("started_at") or ""),
                completed_at=str(s.get("completed_at") or ""),
                final_output=str(s.get("final_output") or ""),
                assistant_messages=list(s.get("assistant_messages") or []),
            )
            for s in (data.get("subagents") or [])
            if isinstance(s, dict)
        ],
        tombstones=list(data.get("tombstones") or []),
        display_errors=list(data.get("display_errors") or []),
        credits=data.get("credits", turn.credits),
        duration_ms=data.get("duration_ms", turn.duration_ms),
        context_usage_pct=data.get("context_usage_pct"),
    )


def _update_context_trajectory(
    running_state: dict[str, Any],
    turn: KiroParsedTurn,
    tier0: dict[str, Any],
) -> None:
    traj = [
        pt
        for pt in (running_state.get("context_trajectory") or [])
        if isinstance(pt, dict) and pt.get("turn_index") != turn.turn_index
    ]
    traj.append({
        "turn_index": turn.turn_index,
        "context_usage_pct": tier0.get("context_usage_pct", turn.context_usage_pct),
        "compacted": bool(turn.compaction_summaries),
        "steering_count": len(turn.steering_loaded),
        "tool_calls": int(tier0.get("total_tool_calls") or len(turn.tool_calls)),
        "tool_output_chars": int(tier0.get("total_tool_output_chars") or 0),
    })
    traj.sort(key=lambda pt: int(pt.get("turn_index") or 0))
    running_state["context_trajectory"] = traj[-12:]


async def analyze_turn_in_session(
    db: AsyncSession,
    turn_id: int,
    *,
    llm_client: LLMClient | None = None,
) -> dict[str, Any]:
    """Run Tier 0 + context-aware Tier 1 analysis on one Turn and refresh RepoSuggestions."""
    turn = await db.get(Turn, turn_id)
    if turn is None:
        return {"status": "missing"}
    sess = await db.get(AgentSession, turn.session_id)
    if sess is None:
        return {"status": "missing"}

    turn.status = "running"
    await db.flush()

    prev_turn_row = (
        await db.execute(
            select(Turn)
            .where(Turn.session_id == sess.id, Turn.turn_index < turn.turn_index)
            .order_by(Turn.turn_index.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    prev_parsed = _hydrate_parsed_turn(prev_turn_row, sess) if prev_turn_row is not None else None
    prev_tier0 = (prev_turn_row.tier0_signals or {}) if prev_turn_row is not None else None

    parsed_turn = _hydrate_parsed_turn(turn, sess)
    tier0 = dict(turn.tier0_signals or {})
    findings = deterministic_turn_findings(parsed_turn, tier0)
    rejected_llm = 0
    analysis_model: str | None = None
    analysis_error: str | None = None
    running_state = dict(sess.running_state or {})

    should_call_llm = (
        settings.ANALYSIS_ENABLED
        and sess.capture_mode == "full"
        and bool(tier0.get("should_run_llm"))
    )

    if should_call_llm:
        used_today = await _daily_turn_llm_calls(db)
        if used_today >= settings.LLM_MAX_CALLS_PER_DAY:
            analysis_error = f"daily analysis cap reached ({used_today}/{settings.LLM_MAX_CALLS_PER_DAY})"
        else:
            system_prompt, user_prompt = _build_turn_prompt(
                turn=parsed_turn,
                tier0=tier0,
                workspace_snapshot=sess.workspace_snapshot,
                running_state=running_state,
                prev_turn=prev_parsed,
                prev_tier0=prev_tier0,
            )
            client = llm_client or get_llm_client()
            res = await run_structured_llm(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                schema=LLMTurnAnalysisOutput,
                purpose="kiro_turn",
                prompt_version=TURN_PROMPT_VERSION,
                client=client,
                mcp_scope=None,  # Tier 1 is strictly single-turn; MCP is used in Tier 2/3 only.
            )
            from ..llm.usage_ledger import record_llm_runs

            await record_llm_runs(
                db,
                res.calls,
                scope="turn",
                repo_id=int(turn.repo_id),
                session_id=int(turn.session_id),
                turn_id=int(turn.id),
            )
            if res.output is None:
                analysis_error = res.error or "turn LLM analysis failed"
                log.warning("turn %s LLM analysis degraded: %s", turn.id, analysis_error)
            else:
                analysis_model = res.model
                output: LLMTurnAnalysisOutput = res.output
                for item in output.findings:
                    if not quote_in_turn(parsed_turn, item.quote, prev_turn=prev_parsed):
                        rejected_llm += 1
                        continue
                    findings.append({
                        "kind": item.kind,
                        "type": item.type,
                        "statement": item.statement.strip()[:300],
                        "entity_key": item.entity_key.strip().lower() if item.entity_key else None,
                        "rule_ref": item.rule_ref.strip() if item.rule_ref else None,
                        "quote": item.quote.strip()[:500],
                        "evidence": {"source": "llm", "turn_index": turn.turn_index},
                        "cost_credits": 0.0,
                        "cost_ms": 0,
                        "source": "llm",
                    })
                if output.session_goal:
                    running_state["goal"] = output.session_goal[:300]
                if output.session_summary_update:
                    running_state["summary"] = output.session_summary_update[:600]
                if output.established_decisions:
                    est = list(running_state.get("established_decisions") or [])
                    for dec in output.established_decisions:
                        d_clean = dec.strip()[:200]
                        if d_clean and d_clean not in est:
                            est.append(d_clean)
                    running_state["established_decisions"] = est[-12:]
                if output.open_requests:
                    running_state["open_requests"] = output.open_requests[:8]
                prior = list(running_state.get("prior_statements") or [])
                for f in findings:
                    if f["kind"] in ("behaviour", "skill", "context") and f["statement"] and f["statement"] not in prior:
                        prior.append(f["statement"])
                running_state["prior_statements"] = prior[-12:]
                tier0["turn_evaluation"] = output.turn_evaluation.model_dump()
                tier0["context_assessment"] = output.context_assessment.model_dump()

    # Always update context trajectory in running_state (even if this turn skipped LLM)
    _update_context_trajectory(running_state, parsed_turn, tier0)
    sess.running_state = sanitize_for_pg(running_state)
    tier0["rejected_llm"] = rejected_llm
    turn.tier0_signals = sanitize_for_pg(tier0)

    # Replace any previous findings for this turn (idempotent re-runs)
    await db.execute(delete(TurnFinding).where(TurnFinding.turn_id == turn.id))
    for f in findings:
        f_clean = sanitize_for_pg(f)
        db.add(
            TurnFinding(
                repo_id=turn.repo_id,
                session_id=turn.session_id,
                turn_id=turn.id,
                kind=f_clean["kind"],
                type=f_clean["type"],
                statement=f_clean["statement"],
                entity_key=f_clean.get("entity_key"),
                rule_ref=f_clean.get("rule_ref"),
                quote=f_clean["quote"],
                evidence=f_clean.get("evidence") or {},
                cost_credits=0.0,
                cost_ms=0,
                source=f_clean.get("source") or "tier0",
            )
        )

    turn.status = "done"
    turn.analysis_model = analysis_model
    turn.analysis_error = sanitize_for_pg(analysis_error[:500]) if analysis_error else None
    await db.flush()

    # Tier 1 is observation-only (weight 1x): never auto-mint repo-level suggestions here.
    # Tier 3 cross-session synthesis is the sole writer of repo_suggestions.
    from .session_collation import schedule_session_collation

    collate_job_id = await schedule_session_collation(db, int(turn.session_id))
    return {
        "status": "done",
        "turn_id": turn.id,
        "findings": len(findings),
        "rejected_llm": rejected_llm,
        "analysis_model": analysis_model,
        "analysis_error": analysis_error,
        "suggestions_count": 0,
        "collate_job_id": collate_job_id,
    }


async def analyze_turn_job(payload: dict[str, Any]) -> dict[str, Any]:
    """Worker job handler for `analyze_turn`."""
    turn_id = int(payload["turn_id"])
    async with session_scope() as db:
        return await analyze_turn_in_session(db, turn_id)


__all__ = [
    "ContextAssessment",
    "KiroSessionMeta",
    "LLMTurnAnalysisOutput",
    "LLMTurnFinding",
    "analyze_turn_in_session",
    "analyze_turn_job",
    "deterministic_turn_findings",
    "parse_kiro_session",
    "quote_in_turn",
]
