"""Background job dispatcher for Unpack's 3-tier session analysis pipeline."""

from __future__ import annotations

from typing import Any


async def dispatch(job_type: str, payload: dict[str, Any]) -> Any:
    from ..pipeline.repo_synthesis import synthesize_repo_job
    from ..pipeline.session_collation import collate_session_job
    from ..pipeline.turn_analysis import analyze_turn_job

    if job_type == "analyze_turn":
        return await analyze_turn_job(payload)
    if job_type == "collate_session":
        return await collate_session_job(payload)
    if job_type == "synthesize_repo":
        return await synthesize_repo_job(payload)
    raise ValueError(f"unknown job type {job_type}")
