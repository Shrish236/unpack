"""CLI sign-in: the OAuth 2.0 device grant (RFC 8628) with rotating refresh tokens."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..analysis import llm
from ..config import settings
from ..db import DB
from ..deps import (
    audit,
    client_ip,
    device_auth,
    not_found,
    now,
    personal_team,
    rate_limit,
    signed_in,
)
from ..errors import ApiError
from ..models import Device, DeviceCode, Invite, Member, RefreshToken, Team, User
from ..security import hash_token, new_id, new_token, new_user_code

router = APIRouter()
CODE_MINUTES = 10
INTERVAL = 5
ACCESS_SECONDS = 3600
REFRESH_DAYS = 90
GRACE = timedelta(seconds=60)


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CodeRequest(Body):
    device_name: str = Field(min_length=1, max_length=80, pattern=r"^[^\x00-\x1f]+$")
    os: str = Field(default="", max_length=80, pattern=r"^[^\x00-\x1f]*$")
    invite: str | None = Field(default=None, max_length=100)


@router.post("/api/v1/device/code")
async def start(body: CodeRequest, request: Request, db: AsyncSession = DB) -> dict[str, Any]:
    await rate_limit(f"code:{client_ip(request)}", 20, 600)
    await db.execute(delete(DeviceCode).where(DeviceCode.expires_at < now() - timedelta(hours=1)))
    if body.invite and await _invite(db, hash_token(body.invite)) is None:
        raise ApiError(400, "invalid_invite", "this invite code is wrong, expired or cancelled")
    device_code = new_token("dc_")
    for _ in range(5):
        code = new_user_code()
        try:
            async with db.begin_nested():
                db.add(DeviceCode(
                    device_code_hash=hash_token(device_code), user_code=code, device_name=body.device_name, os=body.os,
                    invite_hash=hash_token(body.invite) if body.invite else None, expires_at=now() + timedelta(minutes=CODE_MINUTES),
                ))
            break
        except IntegrityError:
            continue
    else:
        raise ApiError(503, "try_again", "no free code; try again")
    base = settings.UNPACK_BASE_URL.rstrip("/")
    return {
        "device_code": device_code, "user_code": code, "verification_uri": f"{base}/device",
        "verification_uri_complete": f"{base}/device?code={code}", "expires_in": CODE_MINUTES * 60, "interval": INTERVAL,
    }


class TokenRequest(Body):
    device_code: str = Field(max_length=200)


@router.post("/api/v1/device/token")
async def token(body: TokenRequest, request: Request, db: AsyncSession = DB) -> dict[str, Any]:
    await rate_limit(f"poll:{client_ip(request)}", 300, 60)
    row = await db.get(DeviceCode, hash_token(body.device_code), with_for_update=True)
    if row is None or row.expires_at <= now():
        raise ApiError(400, "expired_token", "the code expired; run `unpack login` again")
    if row.status == "denied":
        await db.delete(row)
        await db.commit()
        raise ApiError(400, "access_denied", "the request was turned down")
    if row.status == "pending":
        fast = row.last_poll is not None and now() - row.last_poll < timedelta(seconds=INTERVAL - 1)
        row.last_poll = now()
        await db.commit()
        raise ApiError(400, "slow_down" if fast else "authorization_pending", "waiting for approval in the browser")
    device = Device(public_id=new_id(), user_id=row.user_id, team_id=row.team_id, name=row.device_name, os=row.os, last_seen=now())
    db.add(device)
    await db.delete(row)  # works once
    await db.flush()
    return _issue(db, device)


def _issue(db: AsyncSession, device: Device) -> dict[str, Any]:
    access, refresh = new_token("upa_"), new_token("upr_")
    device.previous_access_hash, device.previous_access_expires_at = device.access_hash, device.access_expires_at
    device.access_hash, device.access_expires_at = hash_token(access), now() + timedelta(seconds=ACCESS_SECONDS)
    db.add(RefreshToken(token_hash=hash_token(refresh), device_id=device.id, expires_at=now() + timedelta(days=REFRESH_DAYS)))
    return {"access_token": access, "refresh_token": refresh, "expires_in": ACCESS_SECONDS, "token_type": "Bearer"}


class RefreshRequest(Body):
    refresh_token: str = Field(max_length=200)


@router.post("/api/v1/token/refresh")
async def refresh(body: RefreshRequest, request: Request, db: AsyncSession = DB) -> dict[str, Any]:
    await rate_limit(f"refresh:{client_ip(request)}", 120, 60)
    bad = ApiError(400, "invalid_grant", "this machine is not signed in any more")
    row = await db.get(RefreshToken, hash_token(body.refresh_token), with_for_update=True)
    if row is None or row.expires_at <= now():
        raise bad
    device = await db.get(Device, row.device_id, with_for_update=True)
    if device is None or device.revoked_at is not None:
        raise bad
    if row.used_at is not None and now() - row.used_at > GRACE:
        # An old token came back: it was copied, and nobody can tell which side is the real one.
        await _revoke(db, device, "an old sign-in was used again")
        audit(db, "device_revoked_reuse", team_id=device.team_id, target=device.public_id)
        await db.commit()
        raise bad
    row.used_at = row.used_at or now()  # a second use inside the grace time means the first reply was lost
    await db.execute(delete(RefreshToken).where(RefreshToken.device_id == device.id, RefreshToken.used_at < now() - timedelta(days=REFRESH_DAYS)))
    return _issue(db, device)


async def _revoke(db: AsyncSession, device: Device, why: str) -> None:
    device.revoked_at, device.revoked_why = now(), why
    device.access_hash = device.previous_access_hash = None
    await db.execute(delete(RefreshToken).where(RefreshToken.device_id == device.id))


@router.post("/api/v1/device/logout", status_code=204)
async def device_logout(device: Device = Depends(device_auth), db: AsyncSession = DB) -> None:
    await _revoke(db, device, "signed out")


class Credits(Body):
    days: dict[date, Annotated[float, Field(ge=0, le=1e6, allow_inf_nan=False)]] = Field(max_length=31)


@router.post("/api/v1/credits", status_code=204)
async def credits_used(body: Credits, device: Device = Depends(device_auth)) -> None:
    """What the AI of this machine has cost in the last 30 days. Each report replaces the one before."""
    await rate_limit(f"credits:{device.id}", 60, 60)
    device.credits = {day.isoformat(): used for day, used in body.days.items()}


# the approval page


async def _invite(db: AsyncSession, code_hash: str | None) -> Invite | None:
    if not code_hash:
        return None
    return (await db.execute(select(Invite).where(
        Invite.code_hash == code_hash, Invite.expires_at > now(), Invite.cancelled.is_(False)
    ))).scalar_one_or_none()


async def _pending(db: AsyncSession, user: User, code: str) -> DeviceCode:
    await rate_limit(f"usercode:{user.id}", 20, 600)  # stops guessing
    letters = "".join(c for c in code.upper() if c.isalpha())[:8]
    row = (await db.execute(select(DeviceCode).where(
        DeviceCode.user_code == f"{letters[:4]}-{letters[4:]}", DeviceCode.expires_at > now(), DeviceCode.status == "pending"
    ).with_for_update())).scalar_one_or_none()
    if row is None:
        raise not_found()
    return row


@router.get("/api/device-requests/{code}")
async def look(code: str, user: User = Depends(signed_in), db: AsyncSession = DB) -> dict[str, Any]:
    row = await _pending(db, user, code)
    invite = await _invite(db, row.invite_hash)
    team = await db.get(Team, invite.team_id) if invite else None
    teams = (await db.execute(select(Team).join(Member, Member.team_id == Team.id).where(
        Member.user_id == user.id, Team.personal_user_id.is_(None)).order_by(Team.name))).scalars().all()
    return {
        "code": row.user_code, "device_name": row.device_name, "os": row.os,
        "invited_to": {"id": team.public_id, "name": team.name} if team else None,
        "teams": [{"id": t.public_id, "name": t.name} for t in teams],
        "server_ai": llm.who(),
    }


class Decision(Body):
    approve: bool
    team: str | None = Field(default=None, max_length=40)  # none: the personal space


@router.post("/api/device-requests/{code}")
async def decide(code: str, body: Decision, user: User = Depends(signed_in), db: AsyncSession = DB) -> dict[str, bool]:
    row = await _pending(db, user, code)
    if not body.approve:
        row.status = "denied"
        return {"approved": False}
    team = await personal_team(db, user)
    if body.team:
        chosen = (await db.execute(select(Team).where(Team.public_id == body.team))).scalar_one_or_none()
        if chosen is None:
            raise not_found()
        if await db.get(Member, (chosen.id, user.id)) is None:
            invite = await _invite(db, row.invite_hash)
            if invite is None or invite.team_id != chosen.id:
                raise not_found()
            db.add(Member(team_id=chosen.id, user_id=user.id, role="member"))
            await db.execute(update(Invite).where(Invite.id == invite.id).values(uses=Invite.uses + 1))
            audit(db, "member_joined", user=user, team_id=chosen.id)
        team = chosen
    row.status, row.user_id, row.team_id = "approved", user.id, team.id
    audit(db, "device_approved", user=user, team_id=team.id, target=row.device_name)
    return {"approved": True}


# my devices


def _device(d: Device, team: Team | None) -> dict[str, Any]:
    return {
        "id": d.public_id, "name": d.name, "os": d.os, "cli_version": d.cli_version or None, "last_seen": d.last_seen, "credits": d.credits, "added": d.created_at,
        "removed": d.revoked_at, "removed_why": d.revoked_why or None,
        "team": {"id": team.public_id, "name": team.name, "personal": team.personal_user_id is not None} if team else None,
    }


@router.get("/api/devices")
async def devices(user: User = Depends(signed_in), db: AsyncSession = DB) -> list[dict[str, Any]]:
    rows = (await db.execute(select(Device, Team).outerjoin(Team, Team.id == Device.team_id).where(
        Device.user_id == user.id, (Device.revoked_at.is_(None)) | (Device.revoked_at > now() - timedelta(days=30))
    ).order_by(Device.revoked_at.is_not(None), Device.last_seen.desc()))).all()
    return [_device(d, t) for d, t in rows]


async def _own_device(db: AsyncSession, user: User, device_id: str) -> Device:
    device = (await db.execute(select(Device).where(Device.public_id == device_id, Device.user_id == user.id))).scalar_one_or_none()
    if device is None:
        raise not_found()
    return device


class DeviceChange(Body):
    team: str | None = Field(default=None, max_length=40)


@router.patch("/api/devices/{device_id}")
async def move(device_id: str, body: DeviceChange, user: User = Depends(signed_in), db: AsyncSession = DB) -> dict[str, bool]:
    """Choose where a machine's new results go."""
    device = await _own_device(db, user, device_id)
    team = await personal_team(db, user)
    if body.team:
        found = (await db.execute(select(Team).join(Member, Member.team_id == Team.id).where(
            Team.public_id == body.team, Member.user_id == user.id))).scalar_one_or_none()
        if found is None:
            raise not_found()
        team = found
    device.team_id = team.id
    return {"ok": True}


@router.delete("/api/devices/{device_id}", status_code=204)
async def remove(device_id: str, user: User = Depends(signed_in), db: AsyncSession = DB) -> None:
    device = await _own_device(db, user, device_id)
    if device.revoked_at is None:
        await _revoke(db, device, "removed on the website")
        audit(db, "device_removed", user=user, team_id=device.team_id, target=device.name)
