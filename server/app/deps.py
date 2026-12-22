"""Access rules. Every route uses one of the guards in GUARDS, or is listed in PUBLIC_ROUTES.

What you may not see answers "not found", exactly like something that does not exist.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import Depends, Request
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .config import settings
from .db import get_db, side_engine
from .errors import ApiError
from .models import (
    AuditLog,
    Device,
    Issue,
    Member,
    Repo,
    ServerSetting,
    Session,
    Team,
    User,
    WebSession,
)
from .security import hash_token, new_id

SESSION_COOKIE = "unpack_session"
DEV_GITHUB_ID = -1  # never a real GitHub id


def now() -> datetime:
    return datetime.now(UTC)


def not_found() -> ApiError:
    return ApiError(404, "not_found", "this doesn't exist, or you can't see it")


def audit(db: AsyncSession, action: str, *, user: User | None = None, team_id: int | None = None, target: str = "") -> None:
    db.add(AuditLog(action=action, user_id=user.id if user else None, team_id=team_id, target=target))


async def rate_limit(key: str, limit: int, seconds: int) -> None:
    """At most `limit` calls per `seconds`. Counts even if the request fails later."""
    window = (int(time.time()) // seconds + 1) * seconds  # when it ends
    async with side_engine().begin() as db:
        count = (await db.execute(text(
            "INSERT INTO rate_limits (key, \"window\", count) VALUES (:k, :w, 1) "
            "ON CONFLICT (key, \"window\") DO UPDATE SET count = rate_limits.count + 1 RETURNING count"
        ), {"k": key[:200], "w": window})).scalar_one()
    if count > limit:
        raise ApiError(429, "too_many_requests", "too many tries; wait a moment", headers={"Retry-After": str(seconds)})


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


async def personal_team(db: AsyncSession, user: User) -> Team:
    team = (await db.execute(select(Team).where(Team.personal_user_id == user.id))).scalar_one_or_none()
    if team is None:
        team = Team(public_id=new_id(), name=user.login, personal_user_id=user.id)
        db.add(team)
        await db.flush()
        db.add(Member(team_id=team.id, user_id=user.id, role="admin"))
        await db.flush()
    return team


async def _dev_user(db: AsyncSession) -> User:
    user = (await db.execute(select(User).where(User.github_id == DEV_GITHUB_ID))).scalar_one_or_none()
    if user is None:
        await db.execute(text("SELECT pg_advisory_xact_lock(7001)"))  # two first requests may arrive together
        user = (await db.execute(select(User).where(User.github_id == DEV_GITHUB_ID))).scalar_one_or_none()
    if user is None:
        user = User(github_id=DEV_GITHUB_ID, login=settings.DEV_VIEWER_LOGIN)
        db.add(user)
        await db.flush()
        await personal_team(db, user)
        await db.commit()
    return user


DEV_KEY = "local_github_account"


async def github_identity(db: AsyncSession, user: User) -> tuple[int, str] | None:
    """The person's GitHub account. The local user has one only after connecting it."""
    if user.github_id != DEV_GITHUB_ID:
        return user.github_id, user.login
    row = await db.get(ServerSetting, DEV_KEY)
    return (int(row.value["id"]), str(row.value["login"])) if row else None


# guards


async def signed_in(request: Request, db: AsyncSession = Depends(get_db)) -> User:
    if request.method not in ("GET", "HEAD") and request.headers.get("x-unpack") != "1":
        # Other websites can't send this header, so they can't act with the visitor's cookie.
        raise ApiError(403, "missing_header", "the X-Unpack header is required")
    cookie = request.cookies.get(SESSION_COOKIE)
    if cookie:
        row = await db.get(WebSession, hash_token(cookie))
        if row is not None and row.expires_at > now():
            user = await db.get(User, row.user_id)
            if user is not None:
                return user
    if settings.DEV_VIEWER_LOGIN:
        return await _dev_user(db)
    raise ApiError(401, "not_signed_in", "sign in with GitHub")


async def device_auth(request: Request, db: AsyncSession = Depends(get_db)) -> Device:
    header = request.headers.get("authorization", "")
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""
    hashed = hash_token(token)
    device = None
    if token:
        device = (await db.execute(select(Device).where(
            ((Device.access_hash == hashed) & (Device.access_expires_at > now()))
            | ((Device.previous_access_hash == hashed) & (Device.previous_access_expires_at > now()))
        ))).scalar_one_or_none()
    if device is None or device.revoked_at is not None:
        raise ApiError(401, "invalid_token", "this machine is not signed in")
    if device.last_seen is None or now() - device.last_seen > timedelta(minutes=1):
        device.last_seen = now()
        agent = request.headers.get("user-agent", "")
        if agent.startswith("unpack-cli/"):
            device.cli_version = agent.removeprefix("unpack-cli/")[:20]
    return device


@dataclass
class TeamAccess:
    user: User
    team: Team
    role: str


async def team_member(team_id: str, user: User = Depends(signed_in), db: AsyncSession = Depends(get_db)) -> TeamAccess:
    row = (await db.execute(
        select(Team, Member.role).join(Member, Member.team_id == Team.id).where(Team.public_id == team_id, Member.user_id == user.id)
    )).first()
    if row is None:
        raise not_found()
    return TeamAccess(user, row[0], row[1])


async def team_admin(access: TeamAccess = Depends(team_member)) -> TeamAccess:
    if access.role != "admin":
        raise ApiError(403, "admin_only", "only a team admin can do this")
    return access


async def own_session(session_id: str, user: User = Depends(signed_in), db: AsyncSession = Depends(get_db)) -> Session:
    row = (await db.execute(select(Session).where(Session.public_id == session_id, Session.user_id == user.id))).scalar_one_or_none()
    if row is None:
        raise not_found()
    return row


@dataclass
class RepoAccess:
    user: User
    repo: Repo
    role: str


async def repo_member(repo_id: str, user: User = Depends(signed_in), db: AsyncSession = Depends(get_db)) -> RepoAccess:
    row = (await db.execute(
        select(Repo, Member.role).join(Member, Member.team_id == Repo.team_id).where(Repo.public_id == repo_id, Member.user_id == user.id)
    )).first()
    if row is None:
        raise not_found()
    return RepoAccess(user, row[0], row[1])


@dataclass
class IssueAccess(RepoAccess):
    issue: Issue


async def issue_member(issue_id: str, user: User = Depends(signed_in), db: AsyncSession = Depends(get_db)) -> IssueAccess:
    row = (await db.execute(
        select(Issue, Repo, Member.role).join(Repo, Repo.id == Issue.repo_id).join(Member, Member.team_id == Repo.team_id)
        .where(Issue.public_id == issue_id, Member.user_id == user.id)
    )).first()
    if row is None:
        raise not_found()
    return IssueAccess(user, row[1], row[2], row[0])


GUARDS = (signed_in, device_auth, team_member, team_admin, own_session, repo_member, issue_member)
PUBLIC_ROUTES = {
    "/healthz", "/readyz", "/auth/login", "/auth/callback", "/auth/logout",
    "/api/v1/device/code", "/api/v1/device/token", "/api/v1/token/refresh",  # each checks its own secret
    "/api/v1/github/webhook",  # checks GitHub's signature
    "/api/setup/github",  # creating: localhost or the setup code; deleting has a guard
    "/auth/github/created", "/auth/github/install", "/auth/github/installed",  # only send the browser on; the first checks its one-time state
    "/install.sh", "/cli/{name}", "/", "/{path:path}",
}
