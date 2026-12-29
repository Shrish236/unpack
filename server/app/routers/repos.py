"""Repo pages: what keeps going wrong, what to do about it, and whether it helped."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from unpack_core.rules import split_rules
from unpack_core.schema import Finding, found_by

from ..analysis import fix as fixes
from ..analysis import llm, reanalyse
from ..analysis.compare import DONE, effect
from ..analysis.ingest import belongs, counts
from ..analysis.scope import about, full_name, guidance_of, local, root, root_of, touching, whole
from ..analysis.underneath import eligible, only, shares
from ..config import settings
from ..db import get_db
from ..deps import IssueAccess, RepoAccess, audit, issue_member, now, repo_member, signed_in
from ..errors import ApiError
from ..github import pulls
from ..jobs.queue import enqueue
from ..models import (
    Fix,
    Issue,
    Member,
    PullRequest,
    Repo,
    Session,
    SessionFinding,
    SessionRepo,
    Team,
    User,
)
from ..services import github_app

router = APIRouter()
LEVELS = ["problem", "habit", "maybe"]


@router.get("/api/repos")
async def repos(user: User = Depends(signed_in), db: AsyncSession = Depends(get_db)) -> list[dict[str, Any]]:
    since = now() - timedelta(days=30)
    count = select(Session.repo_id, func.count(distinct(root)).label("n"), func.max(Session.started_at).label("last")).where(
        Session.started_at > since).group_by(Session.repo_id).subquery()
    away = select(SessionRepo.repo_id, func.count(distinct(root)).label("n"), func.max(Session.started_at).label("last")).join(Session, Session.id == SessionRepo.session_id).where(
        Session.started_at > since, SessionRepo.agent.is_(True), Session.repo_id != SessionRepo.repo_id).group_by(SessionRepo.repo_id).subquery()
    last = func.greatest(count.c.last, away.c.last)  # leaves out what is null
    issues = select(Issue.repo_id, func.count().label("n")).where(Issue.status == "open", Issue.level != "maybe").group_by(Issue.repo_id).subquery()
    rows = (await db.execute(
        select(Repo, Team, count.c.n, last, issues.c.n, away.c.n).join(Team, Team.id == Repo.team_id)
        .join(Member, (Member.team_id == Repo.team_id) & (Member.user_id == user.id))
        .outerjoin(count, count.c.repo_id == Repo.id).outerjoin(away, away.c.repo_id == Repo.id).outerjoin(issues, issues.c.repo_id == Repo.id)
        # A folder whose sessions were since found to belong to a real repository is left empty.
        .where((Repo.owner != "local") | select(Session.id).where(Session.repo_id == Repo.id).exists()
               | select(SessionRepo.repo_id).where(SessionRepo.repo_id == Repo.id).exists())
        .order_by(last.desc().nulls_last(), Repo.name)
    )).all()
    return [{
        "id": r.public_id, "name": f"{r.owner}/{r.name}", "team": {"id": t.public_id, "name": t.name, "personal": t.personal_user_id is not None},
        "sessions_30d": n or 0, "elsewhere_30d": a or 0, "last_session": at, "issues": i or 0,
    } for r, t, n, at, i, a in rows]


def _figures(rows: list[Session]) -> dict[str, Any]:
    """Cost per completed task: everything that was spent, divided by the tasks that got done."""
    rated = [s for s in rows if s.outcome != "unknown"]
    done = [s for s in rated if s.outcome in DONE]
    paid = [s for s in rated if s.credits is not None]
    enough = len(rated) >= settings.ISSUE_MIN_SESSIONS and bool(done) and len(paid) == len(rated)
    return {
        "sessions": len(rows), "completed": len(done), "verified": sum(s.outcome == "verified" for s in done),
        "not_done": sum(s.outcome == "not_done" for s in rated), "outcome_unknown": len(rows) - len(rated),
        "credits": round(sum(s.credits or 0 for s in rows), 3) if any(s.credits is not None for s in rows) else None,
        "credits_unknown": sum(s.credits is None for s in rows),
        "credits_per_completed": round(sum(s.credits for s in paid) / len(done), 3) if enough else None,
    }


@router.get("/api/repos/{repo_id}")
async def one(access: RepoAccess = Depends(repo_member), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    repo = access.repo
    team = await db.get(Team, repo.team_id)
    assert team is not None
    every = (await db.execute(select(Session).where(
        about(repo.id), Session.finished.is_(True), Session.started_at > now() - timedelta(days=84)))).scalars().all()
    rows, troubled = whole(every), {root_of(s) for s in every if s.problems}
    weeks: dict[Any, list[Session]] = defaultdict(list)
    for s in rows:
        day = s.started_at.date()
        weeks[day - timedelta(days=day.weekday())].append(s)
    issues = (await db.execute(select(Issue).where(Issue.repo_id == repo.id, Issue.sessions > 0))).scalars().all()
    level = {i.group_key: i.level for i in issues}
    recent: dict[str, set[int]] = defaultdict(set)
    for f in await db.execute(
        select(SessionFinding.group_key, SessionFinding.type, SessionFinding.severity, SessionFinding.verdict, root.label("id"))
        .join(Session, Session.id == SessionFinding.session_id)
        .where(SessionFinding.repo_id == repo.id, Session.started_at > now() - timedelta(days=14), SessionFinding.marked_wrong.is_(False))
    ):
        if belongs(level.get(f.group_key, "problem"), f.type, f.severity, f.verdict):
            recent[f.group_key].add(f.id)
    has_fix = set((await db.execute(select(Fix.issue_id).join(Issue, Issue.id == Fix.issue_id).where(Issue.repo_id == repo.id, Fix.kind != "none"))).scalars())
    prs = {p.issue_id: p for p in (await db.execute(
        select(PullRequest).join(Issue, Issue.id == PullRequest.issue_id).where(Issue.repo_id == repo.id).order_by(PullRequest.id))).scalars()}
    order = {"open": 0, "fixed": 1, "ignored": 2, "wrong": 3, "gone": 4}
    issues = sorted(issues, key=lambda i: (order[i.status], LEVELS.index(i.level), -i.sessions, -(i.credits or 0), i.id))
    return {
        "id": repo.public_id, "name": f"{repo.owner}/{repo.name}", "team": {"id": team.public_id, "name": team.name, "personal": team.personal_user_id is not None},
        "role": access.role, "last_30_days": _figures([s for s in rows if s.started_at > now() - timedelta(days=30)]),
        "weeks": [{"week": w.isoformat(), **_figures(weeks[w])} for w in sorted(weeks)],
        "enough": len(rows) >= settings.ISSUE_MIN_SESSIONS, "needed": settings.ISSUE_MIN_SESSIONS, "figures_need": settings.ISSUE_MIN_SESSIONS,
        "issues": [{**_issue(i), "recent": len(recent[i.group_key]), "has_fix": i.id in has_fix,
                    "pull": _pull(prs[i.id]) if i.id in prs else None} for i in issues],
        "guidance": await _guidance_health(db, repo), "agents": await _agents(db, repo, rows, troubled), "elsewhere": sum(s.repo_id != repo.id for s in rows), "tools": _tools(every),
        "overview": await _overview(db, repo, access.user),
        "checked": len(rows), "reviewed": sum(s.ai == "done" for s in rows),
        "analysing": await reanalyse.running(db, repo.id), "ai": llm.who(),
    }


@router.post("/api/repos/{repo_id}/analyse")
async def analyse(access: RepoAccess = Depends(repo_member), db: AsyncSession = Depends(get_db)) -> dict[str, bool]:
    """Check every stored session again, then redo the problems and the suggested fixes."""
    if not await reanalyse.running(db, access.repo.id):
        await reanalyse.start(db, access.repo.id)
        audit(db, "repo_analysed_again", user=access.user, team_id=access.repo.team_id, target=access.repo.public_id)
    return {"ok": True}


def _tools(rows: list[Session]) -> list[dict[str, Any]]:
    """Connected tools (MCP) over all sessions: how often each was there, used and failing."""
    out: dict[str, dict[str, Any]] = {}
    for s in rows:
        for name, t in (s.tools or {}).items():
            row = out.setdefault(name, {"name": name, "available": 0, "used": 0, "calls": 0, "failed": 0})
            row["available"] += 1
            row["used"] += t["calls"] > 0
            row["calls"] += t["calls"]
            row["failed"] += t["failed"]
    return sorted(out.values(), key=lambda t: (-t["failed"], -t["calls"], t["name"]))


def _who(s: Session) -> str:
    """The custom agents of a session, or nothing for Kiro's own."""
    return ", ".join(a or "Kiro's own agent" for a in (s.places or {}).get("agents", []))


async def _agents(db: AsyncSession, repo: Repo, rows: list[Session], troubled: set[int]) -> list[dict[str, Any]]:
    """How each agent did in the sessions that worked here, and what the agents kept here did elsewhere. Empty without custom agents."""
    if not any(_who(s) for s in rows):
        return []
    names = {i: {"id": public, "name": f"{owner}/{name}"} for i, public, owner, name in await db.execute(
        select(Repo.id, Repo.public_id, Repo.owner, Repo.name).where(Repo.id.in_({s.repo_id for s in rows})))}
    by: dict[tuple[str, str], list[Session]] = defaultdict(list)
    for s in rows:
        by[_who(s), (s.places or {}).get("agent_repo", "") if _who(s) else ""].append(s)
    out = []
    for (who, home), its in by.items():
        where = Counter(s.repo_id for s in its)
        out.append({"name": who, "home": home, "here": home.lower() == full_name(repo).lower(), **_figures(its), "with_problems": sum(root_of(s) in troubled for s in its),
                    "repos": [names[i] | {"sessions": n} for i, n in where.most_common()]})
    return sorted(out, key=lambda a: (not a["name"], -a["sessions"], a["name"]))


async def _guidance_health(db: AsyncSession, repo: Repo) -> dict[str, Any]:
    """How the repository's rules and skills fared wherever they were, by the agent that had them."""
    every = (await db.execute(select(Session).where(
        touching(repo.id), Session.finished.is_(True), Session.started_at > now() - timedelta(days=84)))).scalars().all()
    rows = whole(every)
    known = [s for s in rows if s.guidance is not None]
    who = {root_of(s): _who(s) for s in known}
    by_subagent = {(root_of(s), p) for s in every if s.part_of for p, g in guidance_of(s.guidance, s.repo_id, repo).items() if g.get("loaded")}
    files: dict[str, dict[str, Any]] = {}
    split: dict[str, dict[str, dict[str, int]]] = defaultdict(lambda: defaultdict(lambda: {"available": 0, "loaded": 0, "broken": 0}))
    had: dict[int, set[str]] = {}
    for s in known:
        its = {p: g for p, g in guidance_of(s.guidance, s.repo_id, repo).items() if g.get("scope") == "workspace"}
        had[s.id] = set(its)
        for path, g in its.items():
            f = files.setdefault(path, {"path": path, "kind": g["kind"], "available": 0, "loaded": 0, "broken": 0, "not_opened": 0})
            if g.get("not_opened"):
                f["not_opened"] += 1
                continue
            for x in (f, split[path][who[root_of(s)]]):
                x["available"] += 1
                x["loaded"] += bool(g["loaded"]) or (root_of(s), path) in by_subagent
    broken = (await db.execute(select(SessionFinding.body, SessionFinding.marked_wrong, root, Session.part_of).join(Session, Session.id == SessionFinding.session_id).where(
        SessionFinding.repo_id == repo.id, SessionFinding.session_id.in_([s.id for s in every]), SessionFinding.type.in_(("rule_broken", "loaded_unneeded"))))).all()
    for body, wrong, sid, part_of in broken:
        f = local(Finding.model_validate(body), full_name(repo))
        if f.type == "loaded_unneeded":
            if not wrong and not part_of and f.data.get("file") in files:
                files[f.data["file"]]["unneeded"] = files[f.data["file"]].get("unneeded", 0) + 1
            continue
        path = (f.data.get("rule") or {}).get("path")
        if not wrong and counts(f) and path in files:
            files[path]["broken"] += 1
            split[path][who.get(sid, "")]["broken"] += 1
    for path, body in (await fixes.latest_guidance(db, repo.id)).items():
        if path in files:
            rules = split_rules(body)
            files[path] |= {
                "size": len(body["text"]), "rules": len(rules), "checked": sum(r.checkable for r in rules),
                "unchecked": [r.text[:300] for r in rules if not r.checkable][:50],
            }
    for path, by in split.items():
        if set(by) - {""}:  # the split says something only where a custom agent took part
            files[path]["by_agent"] = sorted(({"agent": a, **n} for a, n in by.items()), key=lambda x: (-x["available"], x["agent"]))
    has = [s for s in known if had[s.id] or s.repo_id == repo.id]
    return {"sessions": len(has), "unknown": len(rows) - len(known), "files": sorted(files.values(), key=lambda f: (-f["broken"], f["path"]))}


async def _overview(db: AsyncSession, repo: Repo, user: User) -> dict[str, Any] | None:
    """What AI found across the sessions. Links only to the reader's own sessions, and nothing that rests on deleted ones."""
    if not repo.overview:
        return None
    ids = {i for p in repo.overview["patterns"] for i in p["sessions"]}
    there = {s.id: s for s in (await db.execute(select(Session).where(Session.id.in_(ids), about(repo.id)))).scalars()} if ids else {}
    patterns = []
    for p in repo.overview["patterns"]:
        found = [there[i] for i in p["sessions"] if i in there]
        if len(found) >= settings.ISSUE_MIN_SESSIONS:
            patterns.append({k: p[k] for k in ("title", "why", "do")} | {"sessions": len(found), "yours": [
                {"id": s.public_id, "title": s.title or s.summary.get("goal") or "Untitled session"} for s in found if s.user_id == user.id][:20]})
    return {"text": repo.overview["text"], "patterns": patterns, "read": repo.overview["read"], "at": repo.overview["at"]}


def _issue(i: Issue) -> dict[str, Any]:
    return {"id": i.public_id, "type": i.type, "title": i.title, "target": i.target, "status": i.status, "sessions": i.sessions,
            "people": i.people, "level": i.level, "detail": i.detail, "under": _in_short(i), "credits": i.credits, "first_seen": i.first_seen, "last_seen": i.last_seen}


def _in_short(i: Issue) -> dict[str, Any] | None:
    s = shares(i.under)
    return s and {**{k: s[k] for k in ("read", "repeated", "unclear")}, "once": len(s["once"]), "groups": [{"title": g["title"], "sessions": len(g["cases"])} for g in s["groups"][:3]]}


def _underneath(i: Issue, mine: dict[int, str], there: set[int]) -> dict[str, Any] | None:
    """What the cases have in common, and what happened once. A few words for each case, and links only to the reader's own sessions."""
    s = shares(only(i.under, there))

    def _cases(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{"what": c["what"], "session": mine.get(c["session"])} for c in cases]
    return s and {**{k: s[k] for k in ("read", "repeated", "unclear", "at")}, "once": _cases(s["once"]), "groups": [
        {k: g[k] for k in ("title", "why", "do")} | {"sessions": len(g["cases"]), "cases": _cases(g["cases"])} for g in s["groups"]]}


def _pull(p: PullRequest) -> dict[str, Any]:
    return {"id": p.public_id, "url": p.url, "number": p.number, "state": p.state, "merged_at": p.merged_at, "path": p.path}


@router.get("/api/issues/{issue_id}")
async def issue(access: IssueAccess = Depends(issue_member), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    i = access.issue
    rows = (await db.execute(
        select(SessionFinding, Session).join(Session, Session.id == SessionFinding.session_id)
        .where(SessionFinding.repo_id == i.repo_id, SessionFinding.group_key == i.group_key, SessionFinding.marked_wrong.is_(False))
        .order_by(Session.started_at.desc(), SessionFinding.id)
    )).all()
    names = {r.id: full_name(r) for r in (await db.execute(select(Repo).where(Repo.id.in_({s.repo_id for _, s in rows})))).scalars()}
    causes: dict[str, set[int]] = defaultdict(set)
    seen: dict[int, dict[str, Any]] = {}
    for f, s in rows:
        found = local(Finding.model_validate(f.body), full_name(access.repo))
        if not belongs(i.level, found.type, found.severity, found.verdict):
            continue
        causes[found.cause or ("none" if found.verdict == "real_problem" else "not_reviewed")].add(root_of(s))
        mine = s.user_id == access.user.id
        # Short evidence for the team. Only the owner gets a link to the session, and nobody gets a name.
        seen.setdefault(root_of(s), {
            "at": s.started_at, "title": found.title, "detail": found.detail[:500], "review": found.verdict_reason, "found_by": found_by(found.type, found.confidence, found.check),
            "session": s.public_id if mine else None, "yours": mine, "credits": found.cost.credits, "basis": found.cost.basis, "model": s.model,
            "worked_in": names[s.repo_id] if s.repo_id != i.repo_id else None, "agent": _who(s),
        })
    fix = (await db.execute(select(Fix).where(Fix.issue_id == i.id).order_by(Fix.id.desc()).limit(1))).scalar_one_or_none()
    pulls_ = (await db.execute(select(PullRequest).where(PullRequest.issue_id == i.id).order_by(PullRequest.id.desc()))).scalars().all()
    files = await fixes.latest_guidance(db, i.repo_id)
    return {
        **_issue(i), "under": _underneath(i, {root_of(s): s.public_id for _, s in rows if s.user_id == access.user.id}, set(seen)), "compares": eligible(i), "repo": {"id": access.repo.public_id, "name": f"{access.repo.owner}/{access.repo.name}"}, "evidence": list(seen.values())[:50],
        "causes": sorted(({"cause": c, "sessions": len(v)} for c, v in causes.items()), key=lambda x: -x["sessions"]),
        "fix": _fix(fix, files) if fix else None, "ai": llm.who(), "github_app": (await github_app(db)).can_open_pulls,
        "needed": settings.ISSUE_MIN_SESSIONS, "on_github": pulls.on_github(access.repo), "can_connect": settings.is_local,
        "pulls": [{**_pull(p), "effect": await effect(db, p) if p.state == "merged" else None} for p in pulls_],
    }


def _fix(fix: Fix, files: dict[str, Any]) -> dict[str, Any]:
    current = files.get(fix.path)
    out = {"id": fix.public_id, "kind": fix.kind, "path": fix.path, "why": fix.body["why"], "text": fix.body["text"],
           "editable": fixes.editable(fix.body), "key": fix.body.get("key"), "by_ai": fix.kind not in ("make_it_load", "edit_header"), "find": fix.body["find"], "diff": None,
           "outdated": current is None or current["content_hash"] != fix.base_hash}
    if fix.kind == "none":
        out["outdated"] = False
    elif current is not None and not out["outdated"]:
        try:
            before = current["text"] if fix.body["op"] != "always_load" else f"---\ninclusion: {current.get('inclusion') or 'manual'}\n---\n"
            if fix.body["op"] in ("header", "headers"):
                before = fixes.raw_of(fix.path, current) or ""
            out["diff"] = fixes.diff(fix.path, before, fixes.apply(before, fix.body))
        except ValueError:
            out["outdated"] = True
    return out


class Status(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["open", "ignored", "wrong"]


@router.patch("/api/issues/{issue_id}")
async def set_status(body: Status, access: IssueAccess = Depends(issue_member), db: AsyncSession = Depends(get_db)) -> dict[str, bool]:
    i = access.issue
    i.status = body.status
    # An ignored issue comes back when it is seen in as many new sessions as it takes to become an issue.
    i.ignored_until_sessions = i.sessions + settings.ISSUE_MIN_SESSIONS if body.status == "ignored" else None
    audit(db, f"issue_{body.status}", user=access.user, team_id=access.repo.team_id, target=i.public_id)
    return {"ok": True}


@router.post("/api/issues/{issue_id}/fix")
async def new_fix(access: IssueAccess = Depends(issue_member), db: AsyncSession = Depends(get_db)) -> dict[str, bool]:
    """Ask for a suggestion, or for a fresh one when the file has changed."""
    if llm.who() is None:
        raise ApiError(409, "ai_off", "there is no AI for writing fixes: neither an API key nor Kiro or Claude Code on this computer")
    await enqueue(db, "suggest_fix", {"issue_id": access.issue.id, "force": True}, dedupe_key=f"fix:{access.issue.id}", max_attempts=2)
    return {"ok": True}


class OpenPull(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fix: str = Field(max_length=40)
    text: str | None = Field(default=None, max_length=2000)  # the user's own wording


@router.post("/api/issues/{issue_id}/pull")
async def open_pull(body: OpenPull, access: IssueAccess = Depends(issue_member), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    fix = (await db.execute(select(Fix).where(Fix.public_id == body.fix, Fix.issue_id == access.issue.id))).scalar_one_or_none()
    if fix is None or fix.kind == "none":
        raise ApiError(404, "not_found", "this suggestion doesn't exist any more")
    return _pull(await pulls.open_pull(db, access, fix, body.text))
