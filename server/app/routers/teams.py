"""Teams, members, invite codes and team settings."""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..analysis.retention import delete_sessions, delete_team
from ..config import settings
from ..db import get_db
from ..deps import TeamAccess, audit, not_found, now, rate_limit, signed_in, team_admin, team_member
from ..errors import ApiError
from ..models import AuditLog, Invite, Member, Repo, Session, Team, User
from ..security import hash_token, new_id, new_token

router = APIRouter()


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewTeam(Body):
    name: str = Field(min_length=1, max_length=80, pattern=r"\S")


@router.post("/api/teams")
async def create(body: NewTeam, user: User = Depends(signed_in), db: AsyncSession = Depends(get_db)) -> dict[str, str]:
    await rate_limit(f"team:{user.id}", 10, 3600)
    team = Team(public_id=new_id(), name=body.name.strip())
    db.add(team)
    await db.flush()
    db.add(Member(team_id=team.id, user_id=user.id, role="admin"))
    audit(db, "team_created", user=user, team_id=team.id)
    return {"id": team.public_id}


@router.get("/api/teams/{team_id}")
async def one(access: TeamAccess = Depends(team_member), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    t = access.team
    members = (await db.execute(select(User, Member.role).join(Member, Member.user_id == User.id).where(Member.team_id == t.id).order_by(User.login))).all()
    out: dict[str, Any] = {
        "id": t.public_id, "name": t.name, "personal": t.personal_user_id is not None, "role": access.role,
        "members": [{"login": u.login, "avatar_url": u.avatar_url, "role": role, "you": u.id == access.user.id} for u, role in members],
        "settings": {k: getattr(t, k) for k in ("session_days", "result_days", "repo_owners", "auto_update")},
        "install": f"curl -fsSL {settings.UNPACK_BASE_URL.rstrip('/')}/install.sh | sh",
    }
    if access.role == "admin":
        invites = (await db.execute(select(Invite).where(Invite.team_id == t.id, Invite.cancelled.is_(False), Invite.expires_at > now()).order_by(Invite.id))).scalars()
        out["invites"] = [{"id": i.public_id, "expires_at": i.expires_at, "uses": i.uses} for i in invites]
    return out


class TeamSettings(Body):
    name: str | None = Field(default=None, min_length=1, max_length=80, pattern=r"\S")
    session_days: int | None = Field(default=None, ge=1, le=365)
    result_days: int | None = Field(default=None, ge=1, le=1095)
    repo_owners: list[str] | None = Field(default=None, max_length=50)
    auto_update: bool | None = None


@router.patch("/api/teams/{team_id}")
async def change(body: TeamSettings, access: TeamAccess = Depends(team_admin), db: AsyncSession = Depends(get_db)) -> dict[str, bool]:
    for k, v in body.model_dump(exclude_none=True).items():
        setattr(access.team, k, sorted({o.strip()[:200] for o in v if o.strip()}) if k == "repo_owners" else v)
    if access.team.result_days < access.team.session_days:
        raise ApiError(400, "invalid_retention", "results must be kept at least as long as full sessions")
    audit(db, "team_settings_changed", user=access.user, team_id=access.team.id)
    return {"ok": True}


@router.delete("/api/teams/{team_id}", status_code=204)
async def remove(confirm: str = Query(), access: TeamAccess = Depends(team_admin), db: AsyncSession = Depends(get_db)) -> None:
    if access.team.personal_user_id is not None:
        raise ApiError(400, "personal_space", "delete your account instead")
    if confirm != access.team.name:
        raise ApiError(400, "not_confirmed", "type the team's name to confirm")
    audit(db, "team_deleted", user=access.user, team_id=access.team.id)
    await delete_team(db, access.team)


class NewInvite(Body):
    days: int = Field(default=7, ge=1, le=30)


@router.post("/api/teams/{team_id}/invites")
async def invite(body: NewInvite, access: TeamAccess = Depends(team_admin), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """The code is shown once; only its hash is kept."""
    if access.team.personal_user_id is not None:
        raise ApiError(400, "personal_space", "create a team to invite people")
    code = new_token("inv_")[:26]
    row = Invite(public_id=new_id(), team_id=access.team.id, code_hash=hash_token(code), expires_at=now() + timedelta(days=body.days))
    db.add(row)
    audit(db, "invite_created", user=access.user, team_id=access.team.id)
    base = settings.UNPACK_BASE_URL.rstrip("/")
    return {"id": row.public_id, "code": code, "link": f"{base}/join?code={code}", "expires_at": row.expires_at,
            "install": f"curl -fsSL {base}/install.sh | sh -s -- --invite {code}"}


@router.delete("/api/teams/{team_id}/invites/{invite_id}", status_code=204)
async def cancel_invite(invite_id: str, access: TeamAccess = Depends(team_admin), db: AsyncSession = Depends(get_db)) -> None:
    row = (await db.execute(select(Invite).where(Invite.public_id == invite_id, Invite.team_id == access.team.id))).scalar_one_or_none()
    if row is None:
        raise not_found()
    row.cancelled = True


class Join(Body):
    code: str = Field(max_length=100)


@router.post("/api/join")
async def join(body: Join, user: User = Depends(signed_in), db: AsyncSession = Depends(get_db)) -> dict[str, str]:
    await rate_limit(f"join:{user.id}", 20, 600)
    row = (await db.execute(select(Invite).where(
        Invite.code_hash == hash_token(body.code.strip()), Invite.expires_at > now(), Invite.cancelled.is_(False)))).scalar_one_or_none()
    if row is None:
        raise ApiError(404, "invalid_invite", "this invite code is wrong, expired or cancelled")
    team = await db.get(Team, row.team_id)
    assert team is not None
    if await db.get(Member, (team.id, user.id)) is None:
        db.add(Member(team_id=team.id, user_id=user.id, role="member"))
        row.uses += 1
        audit(db, "member_joined", user=user, team_id=team.id)
    return {"id": team.public_id, "name": team.name}


async def _member(db: AsyncSession, team: Team, login: str) -> Member:
    m = (await db.execute(select(Member).join(User, User.id == Member.user_id).where(
        Member.team_id == team.id, func.lower(User.login) == login.lower()))).scalar_one_or_none()
    if m is None:
        raise not_found()
    return m


async def _keep_an_admin(db: AsyncSession, m: Member) -> None:
    admins = (await db.execute(select(Member).where(Member.team_id == m.team_id, Member.role == "admin").with_for_update())).scalars().all()
    if m.role == "admin" and len(admins) == 1:
        raise ApiError(409, "last_admin", "a team needs at least one admin")


class Role(Body):
    role: Literal["admin", "member"]


@router.patch("/api/teams/{team_id}/members/{login}")
async def set_role(login: str, body: Role, access: TeamAccess = Depends(team_admin), db: AsyncSession = Depends(get_db)) -> dict[str, bool]:
    m = await _member(db, access.team, login)
    if body.role == "member":
        await _keep_an_admin(db, m)
    m.role = body.role
    audit(db, "role_changed", user=access.user, team_id=access.team.id, target=login)
    return {"ok": True}


@router.delete("/api/teams/{team_id}/members/{login}", status_code=204)
async def remove_member(login: str, access: TeamAccess = Depends(team_member), db: AsyncSession = Depends(get_db)) -> None:
    """An admin removes someone, or a member leaves. Their sessions leave the team with them."""
    m = await _member(db, access.team, login)
    if m.user_id != access.user.id and access.role != "admin":
        raise ApiError(403, "admin_only", "only a team admin can do this")
    if access.team.personal_user_id is not None:
        raise ApiError(400, "personal_space", "you can't leave your personal space")
    await _keep_an_admin(db, m)
    audit(db, "member_removed", user=access.user, team_id=access.team.id, target=login)
    user_id = m.user_id
    await db.delete(m)
    await delete_sessions(db, Session.team_id == access.team.id, Session.user_id == user_id)


@router.delete("/api/teams/{team_id}/repos/{repo_id}", status_code=204)
async def remove_repo(repo_id: str, access: TeamAccess = Depends(team_admin), db: AsyncSession = Depends(get_db)) -> None:
    """Delete everything stored about one repo in this team."""
    repo = (await db.execute(select(Repo).where(Repo.public_id == repo_id, Repo.team_id == access.team.id))).scalar_one_or_none()
    if repo is None:
        raise not_found()
    audit(db, "repo_deleted", user=access.user, team_id=access.team.id, target=f"{repo.owner}/{repo.name}")
    await delete_sessions(db, Session.repo_id == repo.id)
    await db.delete(repo)


@router.get("/api/teams/{team_id}/log")
async def log(access: TeamAccess = Depends(team_admin), db: AsyncSession = Depends(get_db)) -> list[dict[str, Any]]:
    rows = (await db.execute(select(AuditLog, User.login).outerjoin(User, User.id == AuditLog.user_id).where(
        AuditLog.team_id == access.team.id, AuditLog.action != "session_viewed").order_by(AuditLog.id.desc()).limit(200))).all()
    return [{"at": a.at, "who": login, "action": a.action, "target": a.target} for a, login in rows]
