"""Tier 3 Cross-Session Repository Synthesis (with read-only Unpack MCP drill-down).

Runs ONE single headless `kiro-cli` (or configured LLM) session over a compact digest
of the last N analyzed sessions (e.g. 20–30 sessions) for a single repository to surface:
- Ranked cross-session pain points (common failing commands, unused skills, wrong tool calls,
  repeated developer corrections, and context overload).
- Context window health & noisy steering file recommendations.
- High-confidence, semantically deduplicated steering / skill / friction suggestions grounded
  strictly in real verified `TurnFinding` IDs from Postgres.
"""

from __future__ import annotations

import hashlib
import logging
from collections import Counter, defaultdict
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..db import session_scope
from ..llm.agent_config import MCPScope
from ..llm.client import LLMClient, get_llm_client, run_structured_llm
from ..llm.usage_ledger import record_llm_runs
from ..models import (
    AgentSession,
    Repo,
    RepoInsight,
    RepoSuggestion,
    SessionInsight,
    Turn,
    TurnFinding,
)

log = logging.getLogger("unpack.repo_synthesis")

SYNTHESIS_PROMPT_VERSION = 2


class SynthesizedPainPoint(BaseModel):
    category: Literal[
        "command_failures",
        "skill_gaps",
        "tool_misuse",
        "context_overload",
        "repeated_corrections",
        "other",
    ]
    title: str = Field(min_length=4, max_length=140)
    impact_summary: str = Field(min_length=4, max_length=400)
    sessions_affected: int = Field(default=1, ge=0)
    evidence_finding_ids: list[int] = Field(default_factory=list)


class SynthesizedContextHealth(BaseModel):
    summary: str = ""
    overload_sessions_count: int = Field(default=0, ge=0)
    noisy_steering_files: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)


class SynthesizedSuggestion(BaseModel):
    kind: Literal["steering", "skill", "friction"]
    title: str = Field(min_length=4, max_length=140)
    statement: str = Field(min_length=4, max_length=300)
    target_path: str | None = None
    draft_content: str = Field(default="", max_length=4000)
    entity_key: str | None = None
    evidence_finding_ids: list[int] = Field(default_factory=list)


class RepoSynthesisOutput(BaseModel):
    executive_summary: str = Field(min_length=4, max_length=800)
    pain_points: list[SynthesizedPainPoint] = Field(default_factory=list)
    context_health: SynthesizedContextHealth = Field(default_factory=SynthesizedContextHealth)
    suggestions: list[SynthesizedSuggestion] = Field(default_factory=list)


_SYNTHESIS_SYSTEM_PROMPT = """You are Unpack's Tier 3 repository-level engineering synthesizer.

You are given a compact, insights-first digest of the last 20-30 AI coding sessions for a SINGLE repository:
- Overall usage, credits, tool error rates, and context-window pressure / compaction metrics.
- Workspace `.kiro/steering/` and `.kiro/skills/` inventory (loaded vs unused).
- Collated per-session insights (outcome, path assessment, loops, human interventions, skills/steering verdicts, and root-cause findings `[F#<id>]`).

To avoid overloading context, raw session transcripts are NOT included here. If you need to verify
an exact command, turn quote, or steering file before recommending a repo update, call the read-only
`@unpack_db` MCP tools (`get_session_overview`, `get_turn_detail`, `search_repo_findings`,
`get_workspace_config`, `get_existing_suggestions`) — ONLY when needed so we conserve credits.

Your goal is to make EVERY future agent session on this repo produce better output using fewer tokens & credits:
1. Write a crisp 2-3 sentence `executive_summary` naming the biggest recurring pain points and highest-leverage repo update.
2. Rank the top cross-session `pain_points` (common failing commands, unused/missing skills, wrong tool calls, repeated developer corrections, and context overload). Group duplicates instead of listing the same issue twice.
3. Evaluate `context_health`: explain if context overload/compaction is happening, call out overly broad `always` steering files or verbose tool outputs if evidenced, and recommend concrete context hygiene steps.
4. Produce clean, deduplicated, ready-to-adopt `suggestions` (`.kiro/steering/*.md` with `fileMatch` when applicable, `.kiro/skills/<name>/SKILL.md`, `AGENTS.md`/repo docs, or concrete tool/command fixes). Do NOT recommend rules that already exist verbatim or were dismissed.
5. GROUNDING RULE: Only cite real finding IDs (`evidence_finding_ids`) from `[F#<id>]` in the digest or returned by `@unpack_db`. Never invent finding IDs.
"""


def _synth_fingerprint(kind: str, title: str, target_path: str | None, entity_key: str | None) -> str:
    seed = entity_key or target_path or title
    digest = hashlib.sha1(seed.lower().strip().encode("utf-8")).hexdigest()[:16]
    return f"synth:{kind}:{digest}"


async def build_repo_digest(
    db: AsyncSession,
    repo_id: int,
    *,
    window_sessions: int = 30,
) -> dict[str, Any]:
    """Collect a bounded, deterministic digest across the latest `window_sessions` for `repo_id`."""
    repo = await db.get(Repo, repo_id)
    repo_name = f"{repo.owner}/{repo.name}" if repo else f"repo:{repo_id}"

    sessions = list(
        (
            await db.execute(
                select(AgentSession)
                .where(AgentSession.repo_id == repo_id)
                .order_by(desc(AgentSession.last_activity_at), desc(AgentSession.id))
                .limit(max(1, window_sessions))
            )
        ).scalars().all()
    )
    if not sessions:
        return {
            "repo_name": repo_name,
            "sessions_count": 0,
            "turns_count": 0,
            "total_credits": 0.0,
            "finding_lookup": {},
            "prompt_text": "",
        }

    session_ids = [int(s.id) for s in sessions]
    sess_by_id = {int(s.id): s for s in sessions}

    turns = list(
        (
            await db.execute(
                select(Turn)
                .where(Turn.session_id.in_(session_ids))
                .order_by(Turn.session_id, Turn.turn_index)
            )
        ).scalars().all()
    )
    turn_by_id = {int(t.id): t for t in turns}

    findings = list(
        (
            await db.execute(
                select(TurnFinding)
                .where(TurnFinding.session_id.in_(session_ids))
                .order_by(TurnFinding.id)
            )
        ).scalars().all()
    )

    total_credits = 0.0
    total_tool_calls = 0
    failed_tool_calls = 0
    tool_totals: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    steering_loaded_counter: Counter[str] = Counter()
    peak_ctx_by_session: dict[int, float] = {}
    compacted_sessions: set[int] = set()
    overload_notes: list[str] = []

    for t in turns:
        sid = int(t.session_id)
        if t.credits is not None:
            total_credits += float(t.credits)
        total_tool_calls += int(t.tool_calls_count or 0)
        failed_tool_calls += int(t.failed_tool_calls or 0)
        for sp in (t.steering_loaded or []):
            if isinstance(sp, str) and sp:
                steering_loaded_counter[sp] += 1
        parsed = t.parsed if isinstance(t.parsed, dict) else {}
        for tc in parsed.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            tname = str(tc.get("tool_name") or tc.get("name") or "unknown")
            tool_totals[tname][0] += 1
            if tc.get("is_error") or tc.get("status") in ("error", "failed", "denied"):
                tool_totals[tname][1] += 1

        t0 = t.tier0_signals if isinstance(t.tier0_signals, dict) else {}
        ctx_pct = t0.get("context_usage_pct")
        if isinstance(ctx_pct, (int, float)):
            prev_peak = peak_ctx_by_session.get(sid, 0.0)
            if float(ctx_pct) > prev_peak:
                peak_ctx_by_session[sid] = float(ctx_pct)
        if int(t0.get("compaction_count") or 0) > 0:
            compacted_sessions.add(sid)
        ca = t0.get("context_assessment")
        if isinstance(ca, dict) and ca.get("overload_cause"):
            overload_notes.append(
                f"session_id={sid} ({sess_by_id[sid].external_session_id}) T{t.turn_index} (turn_id={t.id}): {ca['overload_cause']}"
            )

    high_ctx_sessions = [sid for sid, pct in peak_ctx_by_session.items() if pct >= 65.0]
    avg_peak_ctx = (
        round(sum(peak_ctx_by_session.values()) / len(peak_ctx_by_session), 1)
        if peak_ctx_by_session
        else None
    )

    latest_snap = next(
        (s.workspace_snapshot for s in sessions if isinstance(s.workspace_snapshot, dict)),
        None,
    ) or {}

    finding_lookup: dict[int, dict[str, Any]] = {}
    for f in findings:
        s = sess_by_id.get(int(f.session_id))
        t = turn_by_id.get(int(f.turn_id))
        finding_lookup[int(f.id)] = {
            "finding_id": int(f.id),
            "session_id": int(f.session_id),
            "external_session_id": s.external_session_id if s else "",
            "session_title": s.title if s else "",
            "turn_id": int(f.turn_id),
            "turn_index": int(t.turn_index) if t else 0,
            "kind": f.kind,
            "type": f.type,
            "statement": f.statement,
            "entity_key": f.entity_key,
            "rule_ref": f.rule_ref,
            "quote": f.quote[:300],
            "cost_credits": float(f.cost_credits or 0.0),
            "cost_ms": int(f.cost_ms or 0),
        }

    # Build bounded prompt text for the single synthesis kiro-cli session
    lines: list[str] = [
        f"## REPOSITORY: {repo_name} (repo_id={repo_id})",
        f"Window: {len(sessions)} sessions, {len(turns)} turns, {total_credits:.2f} Kiro credits total",
        (
            f"Tools: {total_tool_calls} total calls, {failed_tool_calls} failed "
            f"({(failed_tool_calls / total_tool_calls * 100):.1f}% error rate)"
            if total_tool_calls
            else "Tools: 0 calls"
        ),
        (
            f"Context health telemetry: avg_peak_context={f'{avg_peak_ctx}%' if avg_peak_ctx is not None else 'n/a'}, "
            f"high_context_sessions(>=65%)={len(high_ctx_sessions)}, compacted_sessions={len(compacted_sessions)}"
        ),
    ]

    if tool_totals:
        lines.append("\n## TOP TOOLS & ERROR RATES")
        for tname, (calls, errs) in sorted(tool_totals.items(), key=lambda kv: (-kv[1][1], -kv[1][0]))[:15]:
            rate = (errs / calls * 100) if calls else 0.0
            lines.append(f"- {tname}: {calls} calls, {errs} errors ({rate:.0f}%)")

    steering_cfg = latest_snap.get("steering") or []
    skills_cfg = latest_snap.get("skills") or []
    lines.append("\n## WORKSPACE CONFIG (.kiro/)")
    if steering_cfg:
        for st in steering_cfg[:15]:
            if isinstance(st, dict):
                p = st.get("path", "")
                loaded_n = steering_loaded_counter.get(p, 0)
                lines.append(
                    f"- steering {p} (inclusion={st.get('inclusion', 'always')}, loaded_in_turns={loaded_n})"
                )
    else:
        lines.append("- (no steering files)")
    if skills_cfg:
        for sk in skills_cfg[:15]:
            if isinstance(sk, dict):
                lines.append(f"- skill:{sk.get('name')} — {str(sk.get('description') or '')[:120]}")
    else:
        lines.append("- (no workspace skills)")

    session_insights_by_sid: dict[int, SessionInsight] = {}
    for si in (
        await db.execute(
            select(SessionInsight).where(
                SessionInsight.session_id.in_(session_ids),
                SessionInsight.status == "done",
            )
        )
    ).scalars().all():
        session_insights_by_sid[int(si.session_id)] = si

    if overload_notes:
        lines.append("\n## PER-TURN CONTEXT OVERLOAD NOTES")
        for note in overload_notes[:10]:
            lines.append(f"- {note[:220]}")

    # Insights-first digest: pass collated SessionInsights so context stays lean; agent can drill down via @unpack_db MCP.
    if session_insights_by_sid:
        lines.append(
            f"\n## COLLATED SESSION INSIGHTS ({len(session_insights_by_sid)}/{len(sessions)} sessions collated — "
            "use @unpack_db MCP `get_session_overview(session_id=...)` / `get_turn_detail(turn_id=...)` to inspect raw turns on demand)"
        )
        for s in sessions:
            si = session_insights_by_sid.get(int(s.id))
            if si is None:
                continue
            sk_ass = si.skills_assessment if isinstance(si.skills_assessment, dict) else {}
            st_ass = si.steering_assessment if isinstance(si.steering_assessment, dict) else {}
            ctx_v = si.context_verdict if isinstance(si.context_verdict, dict) else {}
            lines.append(
                f"- Session `session_id={s.id}` (external_session_id={s.external_session_id}, outcome={si.outcome}, "
                f"turns={si.turns_analyzed}, human_interventions={si.human_interventions}, "
                f"credits={float(si.total_credits or 0.0):.2f}, peak_ctx={si.peak_context_pct}%): "
                f"{si.session_summary[:240]}"
            )
            if si.path_assessment:
                lines.append(f"  path: {si.path_assessment[:200]}")
            missed_sk = sk_ass.get("skills_missed") or []
            if missed_sk:
                lines.append(f"  skills_missed: {', '.join(str(x) for x in missed_sk[:6])}")
            noisy_st = st_ass.get("steering_ignored_or_noisy") or []
            if noisy_st:
                lines.append(f"  steering_issues: {', '.join(str(x) for x in noisy_st[:6])}")
            if ctx_v.get("summary"):
                lines.append(f"  context: {str(ctx_v['summary'])[:180]}")
            for cf in (si.collated_findings or [])[:6]:
                if isinstance(cf, dict):
                    fids = [f"F#{fid}" for fid in (cf.get("evidence_finding_ids") or []) if fid in finding_lookup]
                    fid_str = f" [{', '.join(fids)}]" if fids else ""
                    lines.append(f"  * ({cf.get('kind')}) {cf.get('title')}: {cf.get('statement')}{fid_str}")

    uncollated_sessions = [s for s in sessions if int(s.id) not in session_insights_by_sid]
    if uncollated_sessions:
        lines.append("\n## UNCOLLATED SESSIONS IN WINDOW (query via `get_session_overview(session_id=...)`)")
        for s in uncollated_sessions[:20]:
            lines.append(
                f"- session_id={s.id} (external_session_id={s.external_session_id}, title={(s.title or '')[:100]})"
            )

    uncollated_findings = [f for f in findings if int(f.session_id) not in session_insights_by_sid]
    if uncollated_findings or not session_insights_by_sid:
        target_findings = uncollated_findings if session_insights_by_sid else findings
        lines.append(f"\n## VERIFIED TURN FINDINGS ({len(target_findings)} uncollated)")
        if not target_findings:
            lines.append("(no turn findings recorded yet; summarize based on usage and tool telemetry)")
        else:
            for f in target_findings[-80:]:
                item = finding_lookup[int(f.id)]
                meta_bits = [f"kind={item['kind']}", f"type={item['type']}"]
                if item["entity_key"]:
                    meta_bits.append(f"entity={item['entity_key']}")
                if item["rule_ref"]:
                    meta_bits.append(f"rule={item['rule_ref']}")
                lines.append(
                    f"- [F#{item['finding_id']}] (session_id={item['session_id']}, turn_id={item['turn_id']}, "
                    f"{item['external_session_id']} T{item['turn_index']}, "
                    f"{', '.join(meta_bits)}, credits={item['cost_credits']:.2f}): "
                    f"{item['statement']} | quote: \"{item['quote'][:160]}\""
                )

    return {
        "repo_name": repo_name,
        "sessions_count": len(sessions),
        "collated_sessions_count": len(session_insights_by_sid),
        "turns_count": len(turns),
        "total_credits": round(total_credits, 4),
        "compacted_sessions_count": len(compacted_sessions),
        "high_context_sessions_count": len(high_ctx_sessions),
        "avg_peak_context_pct": avg_peak_ctx,
        "finding_lookup": finding_lookup,
        "prompt_text": "\n".join(lines),
    }


def _resolve_evidence(
    finding_ids: list[int],
    finding_lookup: dict[int, dict[str, Any]],
) -> tuple[list[dict[str, Any]], int, float, int]:
    """Validate cited finding IDs strictly against Postgres findings and compute real session/credit totals."""
    ev: list[dict[str, Any]] = []
    sessions: set[int] = set()
    turn_costs: dict[int, tuple[float, int]] = {}
    seen_ids: set[int] = set()
    for fid in finding_ids:
        if fid in seen_ids or fid not in finding_lookup:
            continue
        seen_ids.add(fid)
        item = finding_lookup[fid]
        sessions.add(item["session_id"])
        turn_costs[item["turn_id"]] = (item["cost_credits"], item["cost_ms"])
        ev.append({
            "finding_id": fid,
            "session_id": item["session_id"],
            "external_session_id": item["external_session_id"],
            "session_title": item["session_title"],
            "turn_id": item["turn_id"],
            "turn_index": item["turn_index"],
            "type": item["type"],
            "quote": item["quote"],
        })
    total_credits = round(sum(c for c, _ in turn_costs.values()), 4)
    total_ms = sum(ms for _, ms in turn_costs.values())
    return ev[:8], len(sessions), total_credits, total_ms


def serialize_repo_insight(row: RepoInsight) -> dict[str, Any]:
    return {
        "id": int(row.id),
        "window_sessions": int(row.window_sessions or 30),
        "analyzed_sessions_count": int(row.analyzed_sessions_count or 0),
        "analyzed_turns_count": int(row.analyzed_turns_count or 0),
        "total_credits": round(float(row.total_credits or 0.0), 4),
        "model_id": row.model_id,
        "executive_summary": row.executive_summary or "",
        "pain_points": row.pain_points if isinstance(row.pain_points, list) else [],
        "context_health": row.context_health if isinstance(row.context_health, dict) else {},
        "status": row.status,
        "error": row.error,
        "created_at": row.created_at.isoformat() if row.created_at is not None else None,
    }


async def synthesize_repo_in_session(
    db: AsyncSession,
    repo_id: int,
    *,
    window_sessions: int = 30,
    llm_client: LLMClient | None = None,
) -> dict[str, Any]:
    """Run ONE headless LLM synthesis session (with read-only MCP) across up to `window_sessions`."""
    digest = await build_repo_digest(db, repo_id, window_sessions=window_sessions)
    if digest["sessions_count"] == 0:
        return {"status": "empty", "sessions_count": 0, "insight": None}

    mcp_scope = MCPScope(
        repo_id=int(repo_id),
        session_id=None,
        max_calls=max(1, int(settings.MCP_MAX_CALLS_REPO or 6)),
    )
    client = llm_client or get_llm_client()
    res = await run_structured_llm(
        system_prompt=_SYNTHESIS_SYSTEM_PROMPT,
        user_prompt=digest["prompt_text"],
        schema=RepoSynthesisOutput,
        purpose="repo_synthesis",
        prompt_version=SYNTHESIS_PROMPT_VERSION,
        client=client,
        mcp_scope=mcp_scope,
    )

    await record_llm_runs(
        db,
        res.calls,
        scope="repo",
        repo_id=int(repo_id),
    )

    if res.output is None:
        row = RepoInsight(
            repo_id=repo_id,
            window_sessions=window_sessions,
            analyzed_sessions_count=digest["sessions_count"],
            analyzed_turns_count=digest["turns_count"],
            total_credits=digest["total_credits"],
            model_id=res.model,
            executive_summary="",
            pain_points=[],
            context_health={
                "overload_sessions_count": digest["high_context_sessions_count"],
                "compacted_sessions_count": digest["compacted_sessions_count"],
                "avg_peak_context_pct": digest["avg_peak_context_pct"],
            },
            status="failed",
            error=(res.error or "repo synthesis LLM call failed")[:500],
        )
        db.add(row)
        await db.commit()
        await db.refresh(row)
        return {"status": "failed", "error": row.error, "insight": serialize_repo_insight(row)}

    out: RepoSynthesisOutput = res.output
    finding_lookup: dict[int, dict[str, Any]] = digest["finding_lookup"]

    grounded_pain_points: list[dict[str, Any]] = []
    for pp in out.pain_points:
        ev, sess_n, credits, _ms = _resolve_evidence(pp.evidence_finding_ids, finding_lookup)
        grounded_pain_points.append({
            "category": pp.category,
            "title": pp.title.strip(),
            "impact_summary": pp.impact_summary.strip(),
            "sessions_affected": sess_n if ev else int(pp.sessions_affected or 0),
            "credits_affected": credits,
            "evidence": ev,
        })

    ctx_health = {
        "summary": out.context_health.summary.strip(),
        "overload_sessions_count": max(
            int(out.context_health.overload_sessions_count or 0),
            int(digest["high_context_sessions_count"] or 0),
        ),
        "compacted_sessions_count": int(digest["compacted_sessions_count"] or 0),
        "avg_peak_context_pct": digest["avg_peak_context_pct"],
        "noisy_steering_files": [s.strip() for s in out.context_health.noisy_steering_files if s.strip()],
        "recommendations": [r.strip() for r in out.context_health.recommendations if r.strip()],
    }

    insight_row = RepoInsight(
        repo_id=repo_id,
        window_sessions=window_sessions,
        analyzed_sessions_count=digest["sessions_count"],
        analyzed_turns_count=digest["turns_count"],
        total_credits=digest["total_credits"],
        model_id=res.model,
        executive_summary=out.executive_summary.strip(),
        pain_points=grounded_pain_points,
        context_health=ctx_health,
        status="done",
        error=None,
    )
    db.add(insight_row)

    # Upsert high-confidence synthesized suggestions into repo_suggestions (preserving accepted/dismissed)
    existing_rows = (
        await db.execute(select(RepoSuggestion).where(RepoSuggestion.repo_id == repo_id))
    ).scalars().all()
    existing_by_fp = {r.fingerprint: r for r in existing_rows}
    now = datetime.now(UTC)

    upserted_suggestions = 0
    for sug in out.suggestions:
        ev, sess_n, credits, dur_ms = _resolve_evidence(sug.evidence_finding_ids, finding_lookup)
        # Require at least one grounded finding if the repo had findings
        if finding_lookup and not ev:
            continue
        fp = _synth_fingerprint(sug.kind, sug.title, sug.target_path, sug.entity_key)
        existing = existing_by_fp.get(fp)
        if existing is None:
            db.add(
                RepoSuggestion(
                    repo_id=repo_id,
                    fingerprint=fp,
                    kind=sug.kind,
                    title=sug.title.strip()[:140],
                    statement=sug.statement.strip()[:300],
                    target_path=sug.target_path.strip() if sug.target_path else None,
                    draft_content=sug.draft_content.strip(),
                    entity_key=sug.entity_key.strip().lower() if sug.entity_key else None,
                    session_count=max(1, sess_n),
                    occurrence_count=max(1, len(ev)),
                    total_credits=credits,
                    total_duration_ms=dur_ms,
                    evidence=ev,
                    status="open",
                    first_seen_at=now,
                    last_seen_at=now,
                )
            )
        else:
            existing.title = sug.title.strip()[:140]
            existing.statement = sug.statement.strip()[:300]
            existing.target_path = sug.target_path.strip() if sug.target_path else existing.target_path
            if sug.draft_content.strip():
                existing.draft_content = sug.draft_content.strip()
            existing.session_count = max(existing.session_count or 1, sess_n)
            existing.occurrence_count = max(existing.occurrence_count or 1, len(ev))
            existing.total_credits = credits
            existing.total_duration_ms = dur_ms
            existing.evidence = ev
            existing.last_seen_at = now
        upserted_suggestions += 1

    await db.commit()
    await db.refresh(insight_row)
    return {
        "status": "done",
        "insight": serialize_repo_insight(insight_row),
        "suggestions_upserted": upserted_suggestions,
    }


async def synthesize_repo_job(payload: dict[str, Any]) -> dict[str, Any]:
    """Worker job handler for `synthesize_repo`."""
    repo_id = int(payload["repo_id"])
    window = int(payload.get("window_sessions") or 30)
    async with session_scope() as db:
        return await synthesize_repo_in_session(db, repo_id, window_sessions=window)
