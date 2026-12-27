"""Deletes what is too old, and everything that belongs to something deleted."""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import session_scope
from ..models import Session, SessionRepo, Team
from ..storage.blobs import blobs
from .ingest import queue_grouping, queue_rechecks


async def delete_sessions(db: AsyncSession, *where: Any) -> int:
    """Rows with their subagents, linked results and files. The files go after the commit, so a failed delete never leaves broken rows."""
    ids = select(Session.id).where(*where)
    where = (or_(Session.id.in_(ids), Session.part_of.in_(ids)),)
    linked = set((await db.execute(select(SessionRepo.repo_id).join(Session, Session.id == SessionRepo.session_id).where(*where))).scalars())
    rows = (await db.execute(delete(Session).where(*where).returning(Session.blob, Session.repo_id))).all()
    for repo_id in {r.repo_id for r in rows} | linked:
        await queue_grouping(db, repo_id)
    await db.commit()
    for r in rows:
        blobs.delete(r.blob)
    return len(rows)


async def delete_team(db: AsyncSession, team: Team) -> None:
    files = (await db.execute(select(Session.blob).where(Session.team_id == team.id))).scalars().all()
    await db.delete(team)
    await db.commit()
    for f in files:
        blobs.delete(f)


async def retention_job(payload: dict[str, Any]) -> None:
    async with session_scope() as db:
        old = (await db.execute(
            select(Session).join(Team, Team.id == Session.team_id)
            .where(Session.blob.is_not(None), Session.updated_at < func.now() - func.make_interval(0, 0, 0, Team.session_days)).limit(2000)
        )).scalars().all()
        files = [s.blob for s in old]
        for s in old:
            s.blob = None
        await db.commit()
        for f in files:
            blobs.delete(f)
        ids = select(Session.id).join(Team, Team.id == Session.team_id).where(
            Session.updated_at < func.now() - func.make_interval(0, 0, 0, Team.result_days))
        await delete_sessions(db, Session.id.in_(ids))
        await db.execute(text("DELETE FROM rate_limits WHERE \"window\" < extract(epoch FROM now())"))
        await db.execute(text("DELETE FROM audit_log WHERE at < now() - interval '2 years'"))
    async with session_scope() as db:
        await queue_rechecks(db)
    await _orphans()


async def _orphans() -> None:
    """Files that no session points at: what a crash between two steps can leave behind."""
    import time

    async with session_scope() as db:
        known = set((await db.execute(select(Session.blob).where(Session.blob.is_not(None)))).scalars())
    if not blobs.root.is_dir():
        return
    for path in blobs.root.glob("*/*"):
        if path.is_file() and f"{path.parent.name}/{path.name}" not in known and time.time() - path.stat().st_mtime > 86400:
            path.unlink(missing_ok=True)
