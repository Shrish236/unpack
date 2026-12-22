"""Universal LLM usage & cost ledger helpers for Unpack's own analysis calls."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from unpack_core.kiro_transcript import sanitize_pg_text

from ..config import settings
from ..models import AnalysisLLMRun
from .client import LLMCallRecord

# Approximate USD per 1M tokens for direct API backends (fallback when provider doesn't return USD directly).
_API_PRICING_PER_M: dict[str, tuple[float, float]] = {
    "gemini-2.5-flash": (0.15, 0.60),
    "gemini-2.5-flash-lite": (0.075, 0.30),
    "gemini-2.5-pro": (1.25, 10.00),
    "claude-haiku-4-5": (0.80, 4.00),
    "claude-sonnet-4-5": (3.00, 15.00),
    "gpt-4o-mini": (0.15, 0.60),
}


def estimate_api_cost_usd(model: str, input_tokens: int | None, output_tokens: int | None) -> float | None:
    if not input_tokens and not output_tokens:
        return None
    low = (model or "").lower()
    for prefix, (in_rate, out_rate) in _API_PRICING_PER_M.items():
        if prefix in low:
            cost = ((input_tokens or 0) * in_rate + (output_tokens or 0) * out_rate) / 1_000_000.0
            return round(cost, 6)
    return None


def _default_execution_mode(backend: str) -> str:
    b = (backend or "").strip().lower()
    if b in ("kiro", "kiro_cli", "claude_code", "gemini_cli", "codex_cli"):
        return "harness_cli"
    return "api"


def _default_billing_unit(backend: str, credits_used: float | None, estimated_cost_usd: float | None) -> str:
    if credits_used is not None:
        return "credit"
    if estimated_cost_usd is not None:
        return "usd"
    b = (backend or "").strip().lower()
    return "credit" if b in ("kiro", "kiro_cli") else "tokens"


async def record_llm_runs(
    db: AsyncSession,
    calls: list[LLMCallRecord],
    *,
    scope: str,
    repo_id: int | None = None,
    session_id: int | None = None,
    turn_id: int | None = None,
) -> list[AnalysisLLMRun]:
    """Persist one `AnalysisLLMRun` row per LLM attempt (including repairs/errors/quota hits)."""
    rows: list[AnalysisLLMRun] = []
    default_backend = (settings.LLM_BACKEND or "kiro").strip().lower()
    for rec in calls:
        backend = (rec.backend or default_backend).strip().lower()
        execution_mode = rec.execution_mode or _default_execution_mode(backend)
        in_tok = rec.input_tokens if rec.input_tokens else None
        out_tok = rec.output_tokens if rec.output_tokens else None
        est_usd = rec.estimated_cost_usd
        if est_usd is None and execution_mode == "api":
            est_usd = estimate_api_cost_usd(rec.model, in_tok, out_tok)
        billing_unit = rec.billing_unit or _default_billing_unit(backend, rec.credits_used, est_usd)
        row = AnalysisLLMRun(
            scope=scope,
            purpose=rec.purpose,
            repo_id=repo_id,
            session_id=session_id,
            turn_id=turn_id,
            backend=backend,
            execution_mode=execution_mode,
            model=sanitize_pg_text(rec.model or ""),
            effort=rec.effort or (settings.LLM_EFFORT if execution_mode == "harness_cli" else None),
            prompt_version=int(rec.prompt_version or 1),
            attempt=int(rec.attempt or 1),
            billing_unit=billing_unit,
            credits_used=float(rec.credits_used) if rec.credits_used is not None else None,
            input_tokens=in_tok,
            output_tokens=out_tok,
            thinking_tokens=rec.thinking_tokens,
            cached_tokens=rec.cached_tokens,
            estimated_cost_usd=est_usd,
            mcp_tool_calls=int(rec.mcp_tool_calls or 0),
            latency_ms=int(rec.latency_ms or 0),
            status=rec.status or "ok",
            error=sanitize_pg_text(rec.error[:500]) if rec.error else None,
            external_run_id=rec.external_run_id,
            request_hash=rec.request_hash,
        )
        db.add(row)
        rows.append(row)
    if rows:
        await db.flush()
    return rows


async def summarize_analysis_usage(
    db: AsyncSession,
    *,
    repo_id: int | None = None,
    session_id: int | None = None,
    days: int | None = None,
) -> dict[str, Any]:
    """Aggregate Unpack's own analysis overhead by scope, backend, and model."""
    stmt = select(AnalysisLLMRun)
    if repo_id is not None:
        stmt = stmt.where(AnalysisLLMRun.repo_id == repo_id)
    if session_id is not None:
        stmt = stmt.where(AnalysisLLMRun.session_id == session_id)
    if days is not None and days > 0:
        since = datetime.now(UTC) - timedelta(days=days)
        stmt = stmt.where(AnalysisLLMRun.created_at >= since)

    runs = list((await db.execute(stmt.order_by(AnalysisLLMRun.created_at.desc()))).scalars().all())
    by_scope: dict[str, dict[str, Any]] = {}
    by_model: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"backend": "", "model": "", "calls": 0, "credits_used": 0.0, "tokens": 0, "cost_usd": 0.0}
    )

    total_credits = 0.0
    total_usd = 0.0
    total_in = 0
    total_out = 0
    total_mcp = 0
    total_latency = 0
    ok_calls = 0
    error_calls = 0

    for r in runs:
        cr = float(r.credits_used or 0.0)
        usd = float(r.estimated_cost_usd or 0.0)
        itok = int(r.input_tokens or 0)
        otok = int(r.output_tokens or 0)
        mcp = int(r.mcp_tool_calls or 0)
        lat = int(r.latency_ms or 0)

        total_credits += cr
        total_usd += usd
        total_in += itok
        total_out += otok
        total_mcp += mcp
        total_latency += lat
        if r.status == "ok":
            ok_calls += 1
        else:
            error_calls += 1

        sc = by_scope.setdefault(
            r.scope,
            {"calls": 0, "ok_calls": 0, "credits_used": 0.0, "tokens": 0, "cost_usd": 0.0, "mcp_tool_calls": 0},
        )
        sc["calls"] += 1
        if r.status == "ok":
            sc["ok_calls"] += 1
        sc["credits_used"] = round(sc["credits_used"] + cr, 4)
        sc["tokens"] += itok + otok
        sc["cost_usd"] = round(sc["cost_usd"] + usd, 6)
        sc["mcp_tool_calls"] += mcp

        mkey = f"{r.backend}:{r.model or 'default'}"
        bm = by_model[mkey]
        bm["backend"] = r.backend
        bm["model"] = r.model or "default"
        bm["calls"] += 1
        bm["credits_used"] = round(bm["credits_used"] + cr, 4)
        bm["tokens"] += itok + otok
        bm["cost_usd"] = round(bm["cost_usd"] + usd, 6)

    return {
        "total_calls": len(runs),
        "ok_calls": ok_calls,
        "error_calls": error_calls,
        "total_credits": round(total_credits, 4),
        "total_cost_usd": round(total_usd, 6),
        "total_input_tokens": total_in,
        "total_output_tokens": total_out,
        "total_mcp_tool_calls": total_mcp,
        "avg_latency_ms": int(total_latency / len(runs)) if runs else 0,
        "by_scope": by_scope,
        "by_model": list(by_model.values()),
    }
