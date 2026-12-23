"""Which function runs which kind of job."""

from __future__ import annotations

from typing import Any


async def dispatch(job_type: str, payload: dict[str, Any]) -> Any:
    from ..analysis.fix import suggest_fix_job
    from ..analysis.group import group_repo_job
    from ..analysis.overview import repo_overview_job
    from ..analysis.reanalyse import analyse_repo_job
    from ..analysis.retention import retention_job
    from ..github.pulls import follow_pulls_job
    from ..routers.ingest import recheck_job

    jobs = {"group_repo": group_repo_job, "suggest_fix": suggest_fix_job, "retention": retention_job, "recheck": recheck_job,
            "follow_pulls": follow_pulls_job, "analyse_repo": analyse_repo_job, "repo_overview": repo_overview_job}
    if job_type not in jobs:
        raise ValueError(f"unknown job type {job_type}")
    return await jobs[job_type](payload)
