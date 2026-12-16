"""Turn-by-turn Kiro analysis: Tier 0 deterministic findings + Tier 1 Kiro CLI structured LLM findings."""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..db import session_scope
from ..llm.client import LLMClient, get_llm_client, run_structured_llm
from ..models import AgentSession, Turn, TurnFinding
from .kiro_transcript import KiroParsedTurn, KiroSessionMeta, parse_kiro_session
from .suggestions import refresh_repo_suggestions

log = logging.getLogger("unpack.turn_analysis")

TURN_PROMPT_VERSION = 1

_WS_RE = re.compile(r"\s+")


def _norm_ws(text: str) -> str:
    return _WS_RE.sub(" ", (text or "").strip()).lower()


def quote_in_turn(turn: KiroParsedTurn, quote: str) -> bool:
    """Verify that an LLM finding's quote appears verbatim (whitespace-normalized) in the turn."""
    q = _norm_ws(quote)
    if len(q) < 4:
        return False
    for haystack in turn.searchable_texts():
        if q in _norm_ws(haystack):
            return True
    return False


class LLMTurnFinding(BaseModel):
    kind: Literal["behaviour", "friction"]
    type: Literal[
        "correction",
        "rule_ignored",
        "skill_unused",
        "skill_not_followed",
        "unrequested",
        "unsupported_claim",
        "retry_loop",
        "tool_error",
        "provider_error",
        "other",
    ]
    statement: str = Field(min_length=4, max_length=300)
    entity_key: str | None = None
    rule_ref: str | None = None
    quote: str = Field(min_length=4, max_length=500)


class LLMTurnAnalysisOutput(BaseModel):
    findings: list[LLMTurnFinding] = Field(default_factory=list)
    session_summary_update: str = ""
    open_requests: list[str] = Field(default_factory=list)


_TURN_SYSTEM_PROMPT = """You are Unpack, an evidence-strict analyzer for a single AI coding agent turn in Kiro.

Your job:
1. Extract BEHAVIOUR findings when the user corrected or redirected the agent, the agent ignored a loaded steering rule, an available workspace skill matched the prompt but was not used, or the agent did unrequested work.
2. Write each finding's `statement` as a short, reusable rule or actionable fix (e.g. "Always use retry_http instead of raw requests.get", "Do not install new packages without asking").
3. Extract FRICTION findings only when an external tool, host, MCP server, test, or provider repeatedly failed and wasted work; reuse the exact `entity_key` from TIER 0 ENTITIES when applicable.
4. EVERY finding MUST include an exact verbatim `quote` copied word-for-word from the TURN TRANSCRIPT below. Do not paraphrase quotes. If there is no clear finding, return an empty `findings` list.
"""


def _build_turn_prompt(
    *,
    turn: KiroParsedTurn,
    tier0: dict[str, Any],
    workspace_snapshot: dict[str, Any] | None,
    running_state: dict[str, Any],
) -> tuple[str, str]:
    parts: list[str] = []

    if running_state:
        summary = running_state.get("summary") or ""
        open_reqs = running_state.get("open_requests") or []
        prior = running_state.get("prior_statements") or []
        parts.append("## SESSION STATE SO FAR")
        if summary:
            parts.append(f"Summary: {summary[:400]}")
        if open_reqs:
            parts.append("Open requests: " + "; ".join(str(r)[:120] for r in open_reqs[:6]))
        if prior:
            parts.append("Already flagged rules (do not repeat unless violated again): " + "; ".join(prior[:8]))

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

    parts.append("\n## TIER 0 SIGNALS & ENTITIES")
    flags = [f"{f['flag']} ({f['detail']})" for f in tier0.get("flags", [])]
    entities = [f"{e['canonical_key']} ({'FAILED' if e.get('failed') else 'ok'})" for e in tier0.get("entities", [])]
    parts.append(f"Flags: {', '.join(flags) or 'none'}")
    parts.append(f"Entities: {', '.join(entities) or 'none'}")

    parts.append("\n## TURN TRANSCRIPT (copy verbatim quotes ONLY from here)")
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


_BENIGN_SINGLE_MISS_CMDS = frozenset({
    "cmd:grep",
    "cmd:rg",
    "cmd:egrep",
    "cmd:fgrep",
    "cmd:find",
    "cmd:fd",
    "cmd:ls",
    "cmd:stat",
    "cmd:test",
    "cmd:which",
})


def deterministic_turn_findings(turn: KiroParsedTurn, tier0: dict[str, Any]) -> list[dict[str, Any]]:
    """Build zero-LLM Tier 0 findings straight from verified Kiro events (filtering routine 1-off noise)."""
    out: list[dict[str, Any]] = []
    credits = float(turn.credits or 0.0)
    dur_ms = int(turn.duration_ms or 0)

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
            "cost_credits": credits,
            "cost_ms": dur_ms,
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
            "cost_credits": credits,
            "cost_ms": dur_ms,
            "source": "tier0",
        })

    for ent in tier0.get("entities", []):
        if not ent.get("failed"):
            continue
        ekey = str(ent["canonical_key"])
        ekind = str(ent["kind"])
        fail_n = int(ent.get("failure_count") or 1)
        recovered = bool(ent.get("recovered"))
        detail = str(ent.get("detail") or ekey)
        is_loop = fail_n >= 2 or any(
            ekey.split(":", 1)[-1] in rl.get("target", "").lower() for rl in tier0.get("retry_loops", [])
        )
        # Filter routine 1-off search misses (e.g. grep exit 1) and single red->green TDD runs
        if not is_loop and ekey in _BENIGN_SINGLE_MISS_CMDS:
            continue
        if not is_loop and ekind == "test" and recovered:
            continue

        ftype = "retry_loop" if is_loop else ("provider_error" if ekind == "provider" else "tool_error")
        out.append({
            "kind": "friction",
            "type": ftype,
            "statement": f"Recurring {ekind.replace('_', ' ')} failure on {ekey}",
            "entity_key": ekey,
            "rule_ref": None,
            "quote": detail[:400],
            "evidence": {"entity": ent, "retry_loops": tier0.get("retry_loops", [])},
            "cost_credits": credits,
            "cost_ms": dur_ms,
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
    # Build synthetic minimal records or re-wrap directly into KiroParsedTurn
    from .kiro_transcript import KiroDenial, KiroSubagentRun, KiroToolCall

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
    )


async def analyze_turn_in_session(
    db: AsyncSession,
    turn_id: int,
    *,
    llm_client: LLMClient | None = None,
) -> dict[str, Any]:
    """Run Tier 0 + gated Tier 1 analysis on one Turn and refresh RepoSuggestions."""
    turn = await db.get(Turn, turn_id)
    if turn is None:
        return {"status": "missing"}
    sess = await db.get(AgentSession, turn.session_id)
    if sess is None:
        return {"status": "missing"}

    turn.status = "running"
    await db.flush()

    parsed_turn = _hydrate_parsed_turn(turn, sess)
    tier0 = turn.tier0_signals or {}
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
            )
            client = llm_client or get_llm_client()
            res = await run_structured_llm(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                schema=LLMTurnAnalysisOutput,
                purpose="kiro_turn",
                prompt_version=TURN_PROMPT_VERSION,
                client=client,
            )
            if res.output is None:
                analysis_error = res.error or "turn LLM analysis failed"
                log.warning("turn %s LLM analysis degraded: %s", turn.id, analysis_error)
            else:
                analysis_model = res.model
                output: LLMTurnAnalysisOutput = res.output
                credits = float(parsed_turn.credits or 0.0)
                dur_ms = int(parsed_turn.duration_ms or 0)
                for item in output.findings:
                    if not quote_in_turn(parsed_turn, item.quote):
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
                        "cost_credits": credits,
                        "cost_ms": dur_ms,
                        "source": "llm",
                    })
                if output.session_summary_update:
                    running_state["summary"] = output.session_summary_update[:600]
                if output.open_requests:
                    running_state["open_requests"] = output.open_requests[:8]
                prior = list(running_state.get("prior_statements") or [])
                for f in findings:
                    if f["kind"] == "behaviour" and f["statement"] and f["statement"] not in prior:
                        prior.append(f["statement"])
                running_state["prior_statements"] = prior[-12:]
                sess.running_state = running_state

    # Replace any previous findings for this turn (idempotent re-runs)
    await db.execute(delete(TurnFinding).where(TurnFinding.turn_id == turn.id))
    for f in findings:
        db.add(
            TurnFinding(
                repo_id=turn.repo_id,
                session_id=turn.session_id,
                turn_id=turn.id,
                kind=f["kind"],
                type=f["type"],
                statement=f["statement"],
                entity_key=f.get("entity_key"),
                rule_ref=f.get("rule_ref"),
                quote=f["quote"],
                evidence=f.get("evidence") or {},
                cost_credits=float(f.get("cost_credits") or 0.0),
                cost_ms=int(f.get("cost_ms") or 0),
                source=f.get("source") or "tier0",
            )
        )

    turn.status = "done"
    turn.analysis_model = analysis_model
    turn.analysis_error = analysis_error[:500] if analysis_error else None
    await db.flush()

    sug_count = await refresh_repo_suggestions(db, turn.repo_id)
    return {
        "status": "done",
        "turn_id": turn.id,
        "findings": len(findings),
        "rejected_llm": rejected_llm,
        "analysis_model": analysis_model,
        "analysis_error": analysis_error,
        "suggestions_count": sug_count,
    }


async def analyze_turn_job(payload: dict[str, Any]) -> dict[str, Any]:
    """Worker job handler for `analyze_turn`."""
    turn_id = int(payload["turn_id"])
    async with session_scope() as db:
        return await analyze_turn_in_session(db, turn_id)


__all__ = [
    "KiroSessionMeta",
    "LLMTurnAnalysisOutput",
    "LLMTurnFinding",
    "analyze_turn_in_session",
    "analyze_turn_job",
    "deterministic_turn_findings",
    "parse_kiro_session",
    "quote_in_turn",
]
