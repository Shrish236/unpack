"""Finds problems that repeat across a repo's sessions. Counting is done by code alone."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from unpack_core.schema import Finding

from ..config import settings
from ..jobs.queue import enqueue
from ..models import Issue, PullRequest, Session, SessionFinding
from ..security import new_id
from .compare import effect
from .ingest import counts, group_key, target_of

TITLES = {
    "rule_broken": "A written rule is not followed",
    "repeated_failure": "The same failing command is run again and again",
    "repeated_read": "Files that didn't change are read again",
    "untested_edit": "Code is changed and no test is run",
    "ends_with_failing_tests": "Work ends while tests fail",
    "missing_tool": "The agent calls a tool that doesn't exist",
    "outside_limits": "Files outside the person's limits are changed",
    "rewritten_later": "New work is rewritten shortly after",
    "human_correction": "People have to correct the agent",
    "blocked_by_settings": "The agent tries something the settings don't allow",
    "skill_loaded_late": "A skill is loaded after the work has started",
    "skill_partly_followed": "Steps of a skill are left out",
    "skill_not_loaded": "A matching skill is not loaded",
    "guidance_never_loads": "A steering or skill file can never load",
    "guidance_wrong_mode": "A steering file loads at the wrong times",
    "guidance_not_given": "A steering file is not loaded when it should be",
    "guidance_pattern_too_narrow": "A steering file's pattern misses files in folders",
    "guidance_load_failed": "The agent asks for a skill and can't load it",
    "mcp_failing": "A connected tool (MCP) keeps failing",
    "impossible_suggestion": "Answers name commands or files that don't exist",
    "false_claim": "The agent says something was done that the log contradicts",
    "drift": "The result differs from the request",
}


async def group_repo(db: AsyncSession, repo_id: int) -> list[int]:
    """Bring a repo's issues in line with its sessions. Returns the issues that need a suggested fix."""
    await db.execute(text("SELECT pg_advisory_xact_lock(7002, :r)"), {"r": repo_id % 2**31})
    rows = (await db.execute(
        select(SessionFinding.id.label("finding_id"), SessionFinding.group_key, SessionFinding.body, Session.id, Session.user_id, Session.started_at, Session.credits)
        .join(Session, Session.id == SessionFinding.session_id)
        .where(Session.repo_id == repo_id, SessionFinding.marked_wrong.is_(False), SessionFinding.severity == "problem",
               SessionFinding.verdict.not_in(("justified", "not_enough_evidence")))
        .order_by(Session.started_at, SessionFinding.id)
    )).all()
    known = {i.group_key: i for i in (await db.execute(select(Issue).where(Issue.repo_id == repo_id))).scalars()}
    groups: dict[str, list[Any]] = defaultdict(list)
    for r in rows:
        f = Finding.model_validate(r.body)
        key = group_key(repo_id, f)
        if key != r.group_key:  # stored by an older version, which told problems apart in another way
            await db.execute(update(SessionFinding).where(SessionFinding.id == r.finding_id).values(group_key=key))
            if r.group_key in known and key not in known:
                known[key] = known.pop(r.group_key)
                known[key].group_key = key
        if counts(f):
            groups[key].append((f, r))

    want_fix = []
    for key, items in groups.items():
        sessions = {r.id for _, r in items}
        cost = _cost(items)
        costly = cost is not None and cost >= settings.ISSUE_COSTLY_CREDITS
        issue = known.pop(key, None)
        enough = len(sessions) >= settings.ISSUE_MIN_SESSIONS or (len(sessions) >= settings.ISSUE_MIN_SESSIONS_COSTLY and costly)
        if issue is None:
            if not enough:
                continue
            issue = Issue(public_id=new_id(), repo_id=repo_id, group_key=key)
            db.add(issue)
        f = items[-1][0]
        issue.type = f.type
        issue.title = TITLES.get(f.type, f.type.replace("_", " ").capitalize())
        issue.target = target_of(f)
        grew = len(sessions) > (issue.sessions or 0)
        issue.sessions, issue.people, issue.credits = len(sessions), len({r.user_id for _, r in items}), cost
        issue.first_seen, issue.last_seen = items[0][1].started_at, items[-1][1].started_at
        if issue.status == "ignored" and issue.ignored_until_sessions is not None and len(sessions) >= issue.ignored_until_sessions:
            issue.status, issue.ignored_until_sessions = "open", None  # it kept coming back
        elif issue.status == "gone" and enough:
            issue.status = "open"
        elif issue.status in (None, "open"):
            issue.status = "open" if enough else "gone"
        await db.flush()
        if issue.status == "fixed" and grew:
            pr = (await db.execute(select(PullRequest).where(PullRequest.issue_id == issue.id, PullRequest.state == "merged")
                                   .order_by(PullRequest.id.desc()).limit(1))).scalar_one_or_none()
            if pr is not None:
                result = await effect(db, pr)
                if result["result"] in ("still_happens", "got_worse") and result["after"]["with_problem"] >= settings.ISSUE_MIN_SESSIONS:
                    issue.status = "open"  # the merged change did not solve it
        if issue.status == "open" and grew:
            want_fix.append(issue.id)
    for issue in known.values():  # nothing left of it: its sessions were deleted, expired or judged fine
        linked = (await db.execute(select(PullRequest.id).where(PullRequest.issue_id == issue.id).limit(1))).first()
        if linked is None and issue.status in ("open", "gone"):
            await db.execute(delete(Issue).where(Issue.id == issue.id))
        else:
            issue.sessions, issue.people, issue.credits = 0, 0, None
            issue.status = "gone" if issue.status == "open" else issue.status
    return want_fix


def _cost(items: list[Any]) -> float | None:
    """Credits spent on the problem. Overlapping results in one session never add up to more than the session."""
    per_session: dict[int, float] = defaultdict(float)
    known = False
    limits = {}
    for f, r in items:
        limits[r.id] = r.credits
        if f.cost.credits is not None:
            known = True
            per_session[r.id] += f.cost.credits
    if not known:
        return None
    return round(sum(min(c, limits[i]) if limits[i] is not None else c for i, c in per_session.items()), 4)


async def group_repo_job(payload: dict[str, Any]) -> None:
    from ..db import session_scope

    async with session_scope() as db:
        want = await group_repo(db, int(payload["repo_id"]))
        for issue_id in want:
            await enqueue(db, "suggest_fix", {"issue_id": issue_id}, dedupe_key=f"fix:{issue_id}", max_attempts=2)
