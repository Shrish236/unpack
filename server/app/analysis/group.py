"""Finds problems that repeat across a repo's sessions. Counting is done by code alone.

All results count: fixed checks, the reviews of Tier 1 and the summaries of Tier 2. A clear problem is listed from 3 sessions on. Small
things and unanswered questions also need a tenth of all sessions, because in a large repository a few of them are chance."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from typing import Any

from sqlalchemy import delete, distinct, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from unpack_core.schema import Finding, found_by
from unpack_core.shell import as_run

from ..config import settings
from ..jobs.queue import enqueue
from ..models import Issue, PullRequest, Repo, Session, SessionFinding
from ..security import new_id
from .compare import effect
from .ingest import HABITS, group_key, level_of, target_of
from .overview import queue_overview
from .scope import full_name, guidance_of, local, root, touching
from .underneath import only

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
    "condition_broken": "Conditions from the request are broken",
    "left_undone": "Parts of the request are left undone without a word",
    "shortcut": "Problems are worked around instead of solved",
    "ignored_error": "Errors are passed over",
    "wasted_work": "Work is wasted on dead ends",
    "wrong_assumption": "Work is built on things that were not checked",
    "risky_action": "Risky things are done without asking",
    "loaded_unneeded": "Rules or a skill are loaded without need",
}
SHARE = 0.1  # of a repository's sessions, for what is not a clear problem
JUDGES_NEED = 10  # the first version of the questions that asks Tier 2 which files were not needed
NO_FIX_UNASKED = {"repeated_read"}  # guidance rarely helps, so a suggestion is written only when someone asks


def _personal(f: Finding, guidance: dict[str, Any] | None) -> bool:
    """A skill from someone's own folder. The team has no part in it."""
    if f.type == "loaded_unneeded":
        return f.data.get("scope") == "global"
    if not f.type.startswith("skill_"):
        return False
    scopes = {g.get("scope") for p, g in (guidance or {}).items() if f"/skills/{f.target}/" in p}
    return "global" in scopes and "workspace" not in scopes


def _detail(items: list[Any], total: int, more: int) -> dict[str, Any]:
    """What a repeated problem is made of, in sessions. `items`: (finding, row)."""
    by: dict[str, set[int]] = defaultdict(set)
    what: dict[str, set[int]] = defaultdict(set)
    confirmed = set()
    for f, r in items:
        by[found_by(f.type, f.confidence, f.check)].add(r.id)
        if f.verdict == "real_problem" and f.confidence == "measured":
            confirmed.add(r.id)
        name = f.data.get("kind") if f.type == "drift" else f.target if f.type in HABITS and f.type != "human_correction" else ""
        if name:
            what[" ".join(as_run(str(name)).split())[:200]].add(r.id)
    mostly = Counter({k: len(v) for k, v in what.items()})
    return {"of": total, "found_by": {k: len(v) for k, v in by.items()}, "confirmed": len(confirmed), "more": more,
            "mostly": [{"what": k, "sessions": n} for k, n in mostly.most_common(3) if n > 1]}


async def group_repo(db: AsyncSession, repo_id: int) -> list[int]:
    """Bring a repo's issues in line with its sessions. Returns the issues that need a suggested fix."""
    await db.execute(text("SELECT pg_advisory_xact_lock(7002, :r)"), {"r": repo_id % 2**31})
    repo = await db.get(Repo, repo_id)
    if repo is None:
        return []
    rows = (await db.execute(
        select(SessionFinding.id.label("finding_id"), SessionFinding.group_key, SessionFinding.body, root.label("id"), Session.user_id, Session.started_at, Session.credits,
               Session.guidance, Session.part_of)
        .join(Session, Session.id == SessionFinding.session_id)
        .where(SessionFinding.repo_id == repo_id, SessionFinding.marked_wrong.is_(False))
        .order_by(Session.started_at, SessionFinding.id)
    )).all()
    total = (await db.execute(select(func.count(distinct(root))).select_from(Session).where(touching(repo_id), Session.finished.is_(True)))).scalar_one()
    often = max(settings.ISSUE_MIN_SESSIONS, math.ceil(total * SHARE))
    known = {i.group_key: i for i in (await db.execute(select(Issue).where(Issue.repo_id == repo_id))).scalars()}
    groups: dict[str, list[Any]] = defaultdict(list)
    for r in rows:
        f = local(Finding.model_validate(r.body), full_name(repo))
        key = group_key(repo_id, f)
        if key != r.group_key:  # stored by an older version, which told problems apart in another way
            await db.execute(update(SessionFinding).where(SessionFinding.id == r.finding_id).values(group_key=key))
            old = known.get(r.group_key)
            # Several older problems may now be one. What was said about one command must not hide the whole habit.
            if old is not None and key not in known and not (f.type in HABITS and old.target and old.status in ("ignored", "wrong")):
                known[key] = known.pop(r.group_key)
                known[key].group_key = key
        if level_of(f.type, f.severity, f.verdict) and not _personal(f, r.guidance) and not (r.part_of and f.type == "loaded_unneeded"):  # the session itself may have needed it
            groups[key].append((f, r))

    loaded = await _loaded(db, repo) if any(items[0][0].type == "loaded_unneeded" for items in groups.values()) else Counter()
    want_fix = []
    for key, everything in groups.items():
        clear = [(f, r) for f, r in everything if level_of(f.type, f.severity, f.verdict) == "problem"]
        issue = known.pop(key, None)
        everyone = {r.id for _, r in everything}
        sure = len({r.id for _, r in clear})
        level = "problem"
        if sure < settings.ISSUE_MIN_SESSIONS and len(everyone) >= often and len(everyone) > sure:
            level = "habit" if any(level_of(f.type, f.severity, f.verdict) == "habit" for f, _ in everything) else "maybe"
        elif not clear:
            level = issue.level if issue is not None else "habit"
        if issue is not None and issue.status == "fixed":
            level = issue.level  # before and after are compared by the same measure
        items = clear if level == "problem" else everything
        sessions = {r.id for _, r in items}
        if not items:
            if issue is not None:
                known[key] = issue
            continue
        cost = _cost(items)
        costly = cost is not None and cost >= settings.ISSUE_COSTLY_CREDITS
        enough = len(sessions) >= often if level != "problem" else (
            len(sessions) >= settings.ISSUE_MIN_SESSIONS or (len(sessions) >= settings.ISSUE_MIN_SESSIONS_COSTLY and costly))
        had = loaded[items[-1][0].data.get("file")] if items[-1][0].type == "loaded_unneeded" else 0
        if had:  # a file that is of use in most sessions may well be there in the others
            enough = enough and 2 * len(sessions) >= had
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
        issue.level, issue.detail = level, _detail(items, total, len(everyone) - len(sessions)) | ({"loaded": had} if had else {})
        issue.under = only(issue.under, sessions)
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
        if issue.status == "open" and grew and level != "maybe" and f.type not in NO_FIX_UNASKED:
            want_fix.append(issue.id)
    for issue in known.values():  # nothing left of it: its sessions were deleted, expired or judged fine
        linked = (await db.execute(select(PullRequest.id).where(PullRequest.issue_id == issue.id).limit(1))).first()
        if linked is None and issue.status in ("open", "gone"):
            await db.execute(delete(Issue).where(Issue.id == issue.id))
        else:
            issue.sessions, issue.people, issue.credits, issue.under = 0, 0, None, None
            issue.status = "gone" if issue.status == "open" else issue.status
    return want_fix


async def _loaded(db: AsyncSession, repo: Repo) -> Counter[str]:
    """In how many sessions each file was loaded and Tier 2 was asked whether it was needed."""
    out: Counter[str] = Counter()
    for guidance, its, versions in await db.execute(select(Session.guidance, Session.repo_id, Session.versions).where(
            touching(repo.id), Session.part_of.is_(None), Session.finished.is_(True), Session.ai == "done", Session.guidance.is_not(None))):
        if int((versions or {}).get("prompts") or 0) >= JUDGES_NEED:
            out.update(p for p, g in guidance_of(guidance, its, repo).items() if g.get("loaded"))
    return out


def _cost(items: list[Any]) -> float | None:
    """Credits spent on the problem. Overlapping results in one session never add up to more than the session."""
    per_session: dict[int, float] = defaultdict(float)
    known = False
    limits: dict[int, float | None] = {}
    for f, r in items:
        if limits.get(r.id) is None or (r.credits or 0) > limits[r.id]:  # a session costs more than each of its subagents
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
        await queue_overview(db, int(payload["repo_id"]))
