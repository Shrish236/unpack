"""POST /v1/ingest/turn: idempotent turn-level ingest endpoint segregated by repository."""

from __future__ import annotations

import hmac
import json
import re
import zlib
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from unpack_core.kiro_transcript import extract_tier0_signals, parse_kiro_session, sanitize_for_pg

from ..config import settings
from ..db import get_db
from ..deps import bearer
from ..errors import ApiError
from ..jobs.queue import enqueue
from ..models import AgentSession, Repo, Turn
from ..security import hash_token
from ..storage.transcripts import TranscriptStore

router = APIRouter(prefix="/v1")

_LOCAL_URL_RE = re.compile(r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?(/|$)", re.IGNORECASE)


class TurnRepoRef(BaseModel):
    owner: str = Field(min_length=1, max_length=200)
    name: str = Field(min_length=1, max_length=200)
    remote_url: str | None = None
    default_branch: str = "main"


class TurnSessionRef(BaseModel):
    session_id: str = Field(min_length=1, max_length=200)
    schema_version: str = ""
    title: str = ""
    agent_mode: str = ""
    model_id: str = ""
    workspace_paths: list[str] = Field(default_factory=list)
    created_at: str = ""
    last_modified_at: str = ""
    status: str = ""
    description: str = ""


class TurnIngestPayload(BaseModel):
    schema_version: int = 1
    agent: str = "kiro-v3"
    capture_mode: Literal["full", "metadata"] = "full"
    repo: TurnRepoRef
    session: TurnSessionRef
    turn_index: int = Field(ge=1)
    lines: list[Any] = Field(default_factory=list)
    sub_executions: dict[str, list[Any]] = Field(default_factory=dict)
    workspace_snapshot: dict[str, Any] | None = None
    redactions: dict[str, int] = Field(default_factory=dict)
    captured_at: str | None = None


def _is_local_mode() -> bool:
    return bool(settings.DEV_VIEWER_LOGIN) or bool(_LOCAL_URL_RE.match(settings.UNPACK_BASE_URL or ""))


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def _decode_body(raw: bytes, content_encoding: str) -> bytes:
    if content_encoding.lower() == "gzip":
        if len(raw) > settings.MAX_PAYLOAD_COMPRESSED_BYTES:
            raise ApiError(413, "payload_too_large", "compressed payload is over 25 MB")
        try:
            decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
            out = decompressor.decompress(raw, settings.MAX_PAYLOAD_UNCOMPRESSED_BYTES + 1)
        except zlib.error as exc:
            raise ApiError(415, "unsupported_encoding", "body is not valid gzip") from exc
        if len(out) > settings.MAX_PAYLOAD_UNCOMPRESSED_BYTES:
            raise ApiError(413, "payload_too_large", "uncompressed payload is over 150 MB")
        return out
    if len(raw) > settings.MAX_PAYLOAD_UNCOMPRESSED_BYTES:
        raise ApiError(413, "payload_too_large", "payload is over 150 MB")
    return raw


async def _authorize_turn_ingest(request: Request, db: AsyncSession, owner: str, name: str) -> Repo | None:
    """Validate bearer token on non-local servers; allow seamless local laptop ingest when running locally."""
    token = bearer(request)
    if token:
        if settings.ADMIN_TOKEN and hmac.compare_digest(token, settings.ADMIN_TOKEN):
            return None
        repo = (
            await db.execute(select(Repo).where(Repo.ingest_token_hash == hash_token(token)))
        ).scalar_one_or_none()
        if repo is None:
            raise ApiError(401, "invalid_token", "unknown ingest token")
        if repo.owner.lower() != owner.lower() or repo.name.lower() != name.lower():
            raise ApiError(403, "repo_mismatch", "the payload repository is not the token's repository")
        return repo
    if _is_local_mode():
        return None
    raise ApiError(401, "invalid_token", "missing ingest token")


async def _get_or_create_repo(db: AsyncSession, ref: TurnRepoRef) -> Repo:
    repo = (
        await db.execute(select(Repo).where(Repo.owner == ref.owner, Repo.name == ref.name))
    ).scalar_one_or_none()
    if repo is not None:
        return repo
    repo = Repo(
        owner=ref.owner,
        name=ref.name,
        remote_url=ref.remote_url or f"https://github.com/{ref.owner}/{ref.name}.git",
        default_branch=ref.default_branch or "main",
        status="active",
    )
    db.add(repo)
    await db.flush()
    return repo


@router.post("/ingest/turn")
async def ingest_turn(request: Request, db: Annotated[AsyncSession, Depends(get_db)]) -> JSONResponse:
    content_type = request.headers.get("content-type", "")
    if not content_type.startswith("application/json"):
        raise ApiError(415, "unsupported_encoding", "Content-Type must be application/json")

    raw = await request.body()
    payload_bytes = _decode_body(raw, request.headers.get("content-encoding", ""))
    try:
        obj = json.loads(payload_bytes.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ApiError(400, "invalid_payload", "body is not valid JSON") from exc
    if not isinstance(obj, dict):
        raise ApiError(400, "invalid_payload", "body must be a JSON object")
    obj = sanitize_for_pg(obj)
    if obj.get("schema_version", 1) != 1:
        raise ApiError(422, "unsupported_schema_version", "unsupported schema_version", {"supported": [1]})

    try:
        data = TurnIngestPayload.model_validate(obj)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first.get("loc", ()))
        raise ApiError(400, "invalid_payload", f"{where}: {first.get('msg')}") from exc

    authed_repo = await _authorize_turn_ingest(request, db, data.repo.owner, data.repo.name)
    repo = authed_repo or await _get_or_create_repo(db, data.repo)

    now = datetime.now(UTC)
    agent_sess = (
        await db.execute(
            select(AgentSession).where(
                AgentSession.repo_id == repo.id,
                AgentSession.external_session_id == data.session.session_id,
            )
        )
    ).scalar_one_or_none()
    if agent_sess is None:
        agent_sess = AgentSession(
            repo_id=repo.id,
            external_session_id=data.session.session_id,
            agent=data.agent,
            title=data.session.title,
            model_id=data.session.model_id,
            agent_mode=data.session.agent_mode,
            capture_mode=data.capture_mode,
            workspace_paths=data.session.workspace_paths,
            workspace_snapshot=data.workspace_snapshot,
            started_at=_parse_iso(data.session.created_at) or now,
            last_activity_at=now,
        )
        db.add(agent_sess)
        await db.flush()
    else:
        if data.session.title:
            agent_sess.title = data.session.title
        if data.session.model_id:
            agent_sess.model_id = data.session.model_id
        if data.session.agent_mode:
            agent_sess.agent_mode = data.session.agent_mode
        if data.workspace_snapshot and not agent_sess.workspace_snapshot:
            agent_sess.workspace_snapshot = data.workspace_snapshot
        agent_sess.last_activity_at = now

    existing_turn = (
        await db.execute(
            select(Turn).where(
                Turn.session_id == agent_sess.id,
                Turn.turn_index == data.turn_index,
            )
        )
    ).scalar_one_or_none()
    if existing_turn is not None:
        return JSONResponse(
            {
                "repo": f"{repo.owner}/{repo.name}",
                "session_id": agent_sess.id,
                "external_session_id": agent_sess.external_session_id,
                "turn_id": existing_turn.id,
                "turn_index": existing_turn.turn_index,
                "status": existing_turn.status,
                "deduplicated": True,
            },
            status_code=200,
        )

    parsed_sess = parse_kiro_session(
        session_meta=data.session.model_dump(),
        lines=data.lines,
        sub_executions=data.sub_executions,
        start_turn_index=data.turn_index,
    )
    parsed_turn = parsed_sess.turns[0] if parsed_sess.turns else None
    avail_skills = [
        str(s.get("name") or "")
        for s in (agent_sess.workspace_snapshot or {}).get("skills", [])
        if isinstance(s, dict) and s.get("name")
    ]
    prev_turn = (
        await db.execute(
            select(Turn)
            .where(Turn.session_id == agent_sess.id, Turn.turn_index < data.turn_index)
            .order_by(Turn.turn_index.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    prev_ctx_pct: float | None = None
    if prev_turn is not None and isinstance(prev_turn.tier0_signals, dict):
        raw_prev = prev_turn.tier0_signals.get("context_usage_pct")
        if isinstance(raw_prev, (int, float)):
            prev_ctx_pct = float(raw_prev)

    tier0 = (
        sanitize_for_pg(
            extract_tier0_signals(
                parsed_turn,
                available_skills=avail_skills,
                prev_context_usage_pct=prev_ctx_pct,
            )
        )
        if parsed_turn
        else {}
    )

    transcript_uri: str | None = None
    if data.capture_mode == "full":
        transcript_uri = TranscriptStore().write_turn(
            repo_id=repo.id,
            external_session_id=data.session.session_id,
            turn_index=data.turn_index,
            payload=obj,
        )

    parsed_dict = sanitize_for_pg(parsed_turn.as_dict()) if parsed_turn else {}
    turn = Turn(
        session_id=agent_sess.id,
        repo_id=repo.id,
        turn_index=data.turn_index,
        execution_id=sanitize_for_pg(parsed_turn.execution_id) if parsed_turn else "",
        prompt=sanitize_for_pg(parsed_turn.prompt) if parsed_turn else "",
        stop_reason=sanitize_for_pg(parsed_turn.stop_reason) if parsed_turn else "",
        credits=parsed_turn.credits if parsed_turn else None,
        duration_ms=parsed_turn.duration_ms if parsed_turn else None,
        tool_calls_count=int(tier0.get("total_tool_calls", 0)),
        failed_tool_calls=int(tier0.get("failed_tool_calls", 0)),
        steering_loaded=sanitize_for_pg(list(parsed_turn.steering_loaded)) if parsed_turn else [],
        parsed=parsed_dict,
        tier0_signals=tier0,
        transcript_uri=transcript_uri,
        status="queued",
        started_at=_parse_iso(parsed_turn.started_at) if parsed_turn else None,
        ended_at=_parse_iso(parsed_turn.ended_at) if parsed_turn else None,
    )
    db.add(turn)
    await db.flush()

    await enqueue(db, "analyze_turn", {"turn_id": turn.id}, dedupe_key=f"turn:{turn.id}")
    return JSONResponse(
        {
            "repo": f"{repo.owner}/{repo.name}",
            "session_id": agent_sess.id,
            "external_session_id": agent_sess.external_session_id,
            "turn_id": turn.id,
            "turn_index": turn.turn_index,
            "status": turn.status,
            "should_run_llm": bool(tier0.get("should_run_llm", False)),
            "deduplicated": False,
        },
        status_code=202,
    )
