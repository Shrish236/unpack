"""What the CLI calls: upload a session, and fetch its settings."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import zlib
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ..analysis.ingest import prepare, recheck, store
from ..config import settings
from ..db import DB, session_scope
from ..deps import device_auth, rate_limit
from ..errors import ApiError
from ..models import Device, Session, Team, User

router = APIRouter()
log = logging.getLogger("unpack.ingest")
_slots = asyncio.Semaphore(4)  # checking an upload is heavy work; the rest wait their turn


def _version(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])


async def _body(request: Request) -> bytes:
    """The upload, unpacked, with both sizes limited while reading."""
    zipped = request.headers.get("content-encoding", "") == "gzip"
    unzip = zlib.decompressobj(31) if zipped else None
    out = bytearray()
    size = 0
    try:
        async for chunk in request.stream():
            size += len(chunk)
            if size > settings.MAX_PAYLOAD_COMPRESSED_BYTES:
                raise ApiError(413, "too_large", "the session is too large")
            out += unzip.decompress(chunk, settings.MAX_PAYLOAD_UNCOMPRESSED_BYTES + 1 - len(out)) if unzip else chunk
            if len(out) > settings.MAX_PAYLOAD_UNCOMPRESSED_BYTES or (unzip and unzip.unconsumed_tail):
                raise ApiError(413, "too_large", "the session is too large")
        if unzip and not unzip.eof:
            raise ApiError(400, "invalid_gzip", "the upload was cut off")
    except zlib.error as exc:
        raise ApiError(400, "invalid_gzip", "the upload is damaged") from exc
    return bytes(out)


@router.put("/api/v1/sessions/{external_id}")
async def upload(external_id: str, request: Request, device: Device = Depends(device_auth), db: AsyncSession = DB) -> dict[str, Any]:
    cli = request.headers.get("user-agent", "").removeprefix("unpack-cli/")
    if _version(cli) < _version(settings.MIN_CLI_VERSION):
        raise ApiError(426, "cli_too_old", f"update needed: this server needs Unpack {settings.MIN_CLI_VERSION} or newer")
    await rate_limit(f"upload:{device.id}", 600, 60)
    await db.commit()  # no transaction stays open while the upload is read and checked
    raw = await _body(request)
    async with _slots:
        up, figures, used = await asyncio.to_thread(prepare, raw)
    row, changed = await store(db, device, external_id, up, figures, used)
    return {"id": row.public_id, "changed": changed, "url": f"{settings.UNPACK_BASE_URL.rstrip('/')}/sessions/{row.public_id}"}


def release() -> dict[str, Any] | None:
    """The newest signed release, if one was published."""
    path = Path(settings.CLI_RELEASE_FILE) if settings.CLI_RELEASE_FILE else None
    if path is None:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {k: data[k] for k in ("version", "url", "sha256", "signature")} | {
            "rollout_pct": int(data.get("rollout_pct", 100)), "stopped": bool(data.get("stopped", False))}
    except (OSError, ValueError, KeyError):
        log.error("the CLI release file can't be read")
        return None


@router.get("/api/v1/cli/config")
async def cli_config(device: Device = Depends(device_auth), db: AsyncSession = DB) -> dict[str, Any]:
    user = await db.get(User, device.user_id)
    team = await db.get(Team, device.team_id) if device.team_id else None
    assert user is not None
    return {
        "user": user.login, "team": team.name if team else None, "ai": user.ai_enabled,
        "daily_credits": settings.DAILY_CREDITS if user.daily_credits is None else user.daily_credits,
        "analysis_model": settings.ANALYSIS_MODEL or None, "metadata_only": user.metadata_only, "excluded_repos": user.excluded_repos, "min_cli": settings.MIN_CLI_VERSION,
        "auto_update": team.auto_update if team else True, "release": release(),
    }


async def recheck_job(payload: dict[str, Any]) -> None:
    """Run improved code checks on one stored session."""
    async with session_scope() as db:
        row = await db.get(Session, int(payload["session_id"]))
        if row is not None:
            await recheck(db, row)
