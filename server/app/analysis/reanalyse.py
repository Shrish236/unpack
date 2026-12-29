""""Analyse again": every stored session of one repository, then its problems, then its suggested fixes."""

from __future__ import annotations

from typing import Any

from sqlalchemy import exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import session_scope
from ..jobs.queue import enqueue
from ..models import Issue, Job, PullRequest, Session
from .group import NO_FIX_UNASKED, group_repo
from .ingest import recheck
from .scope import touching

BATCH = 20  # so that one job never runs into the time limit


async def running(db: AsyncSession, repo_id: int) -> bool:
    return (await db.execute(select(Job.id).where(
        Job.status.in_(("queued", "running")), Job.payload["repo_id"].as_integer() == repo_id,
        or_(Job.type.in_(("analyse_repo", "repo_overview")), (Job.type == "suggest_fix") & Job.payload.has_key("fresh")),
    ).limit(1))).first() is not None


async def start(db: AsyncSession, repo_id: int, after: int = 0) -> None:
    await enqueue(db, "analyse_repo", {"repo_id": repo_id, "after": after}, dedupe_key=f"analyse:{repo_id}", max_attempts=2)


async def analyse_repo_job(payload: dict[str, Any]) -> None:
    repo_id = int(payload["repo_id"])
    async with session_scope() as db:
        ids = (await db.execute(select(Session.id).where(
            touching(repo_id), Session.id > int(payload["after"]), Session.blob.is_not(None), Session.capture_mode == "full",
            Session.finished.is_(True)).order_by(Session.id).limit(BATCH))).scalars().all()
    for i in ids:
        async with session_scope() as db:
            row = await db.get(Session, i, with_for_update=True)
            if row is not None:
                await recheck(db, row)
    async with session_scope() as db:
        if len(ids) == BATCH:
            await start(db, repo_id, ids[-1])
            return
        await group_repo(db, repo_id)
        await enqueue(db, "repo_overview", {"repo_id": repo_id}, dedupe_key=f"overview:{repo_id}", max_attempts=2)
        # A fix that already became a pull request is in people's hands.
        in_use = exists().where(PullRequest.issue_id == Issue.id, PullRequest.state != "closed")
        for issue_id in (await db.execute(select(Issue.id).where(Issue.repo_id == repo_id, Issue.status == "open", Issue.level != "maybe",
                                                              Issue.type.not_in(NO_FIX_UNASKED), ~in_use))).scalars():
            await enqueue(db, "suggest_fix", {"issue_id": issue_id, "repo_id": repo_id, "force": True, "fresh": True},
                          dedupe_key=f"fresh:{issue_id}", max_attempts=2)
