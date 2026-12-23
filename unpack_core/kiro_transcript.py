"""Reads the records of a Kiro V3 session log."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import unquote


def sanitize_pg_text(text: str) -> str:
    """Strip NUL bytes (`\\x00`) and lone UTF-16 surrogates that PostgreSQL TEXT/JSONB reject."""
    if "\x00" in text:
        text = text.replace("\x00", "")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        text = text.encode("utf-8", errors="replace").decode("utf-8")
    return text


def sanitize_for_pg(value: Any) -> Any:
    """Recursively sanitize strings inside JSON-like structures for PostgreSQL TEXT/JSONB storage."""
    if isinstance(value, str):
        return sanitize_pg_text(value)
    if isinstance(value, list):
        return [sanitize_for_pg(item) for item in value]
    if isinstance(value, tuple):
        return [sanitize_for_pg(item) for item in value]
    if isinstance(value, dict):
        return {
            (sanitize_pg_text(k) if isinstance(k, str) else k): sanitize_for_pg(v)
            for k, v in value.items()
        }
    return value


DENIED_STATUSES = frozenset({"denied", "rejected", "declined", "cancelled", "canceled"})

_MCP_TOOL_RE = re.compile(r"^mcp_([A-Za-z0-9_-]+?)_(.+)$")
_DENIED_TEXT_RE = re.compile(
    r"(?i)\b(denied|rejected|declined|cancel+ed)\b[^.\n]{0,40}\bby\s+(the\s+)?user\b|"
    r"user\s+(denied|rejected|declined|cancel+ed)"
)


def _flatten_text(value: Any) -> str:
    """Flatten string or structured content blocks into plain text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("text", "content", "message", "output", "summary"):
            if key in value and value[key] is not None:
                text = _flatten_text(value[key])
                if text:
                    return text
        return ""
    if isinstance(value, list):
        parts = [_flatten_text(item) for item in value]
        return "\n".join(p for p in parts if p)
    return str(value)


def _parse_iso_ms(start: str, end: str) -> int | None:
    if not start or not end:
        return None
    try:
        dt_start = datetime.fromisoformat(start)
        dt_end = datetime.fromisoformat(end)
        delta_ms = int((dt_end - dt_start).total_seconds() * 1000)
        return max(0, delta_ms)
    except ValueError:
        return None


def record_dedupe_key(raw: dict[str, Any], raw_line: str | None = None) -> str:
    """Build `(engine_id)#(sha256[:12])` so repeated approval IDs remain distinct while exact replays dedupe."""
    canonical = (
        raw_line.strip()
        if raw_line is not None
        else json.dumps(raw, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    )
    digest = hashlib.sha256(canonical.encode("utf-8", errors="replace")).hexdigest()[:12]
    rec_id = str(raw.get("id") or "")
    return f"{rec_id}#{digest}" if rec_id else f"anon#{digest}"


def _unwrap_record(raw: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    """Return `(record_type, timestamp, payload)` for wrapped or flat Kiro V3 records."""
    ts = str(raw.get("timestamp") or raw.get("ts") or "")
    payload = raw.get("payload")
    if isinstance(payload, dict):
        rec_type = str(payload.get("type") or raw.get("type") or "")
        return rec_type, ts, payload
    rec_type = str(raw.get("type") or "")
    return rec_type, ts, raw


@dataclass
class KiroSessionMeta:
    session_id: str = ""
    schema_version: str = ""
    title: str = ""
    agent_mode: str = ""
    model_id: str = ""
    workspace_paths: list[str] = field(default_factory=list)
    created_at: str = ""
    last_modified_at: str = ""
    status: str = ""
    description: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> KiroSessionMeta:
        if not isinstance(data, dict):
            return cls()
        raw_paths = data.get("workspacePaths") or data.get("workspace_paths") or []
        if isinstance(raw_paths, str):
            paths = [raw_paths]
        elif isinstance(raw_paths, list):
            paths = [str(p) for p in raw_paths if isinstance(p, str) and p.strip()]
        else:
            paths = []
        return cls(
            session_id=str(data.get("id") or data.get("sessionId") or data.get("session_id") or ""),
            schema_version=str(data.get("schemaVersion") or data.get("schema_version") or ""),
            title=str(data.get("title") or ""),
            agent_mode=str(data.get("agentMode") or data.get("agent_mode") or ""),
            model_id=str(data.get("modelId") or data.get("model_id") or ""),
            workspace_paths=paths,
            created_at=str(data.get("createdAt") or data.get("created_at") or ""),
            last_modified_at=str(data.get("lastModifiedAt") or data.get("last_modified_at") or ""),
            status=str(data.get("status") or ""),
            description=str(data.get("description") or ""),
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "schema_version": self.schema_version,
            "title": self.title,
            "agent_mode": self.agent_mode,
            "model_id": self.model_id,
            "workspace_paths": list(self.workspace_paths),
            "created_at": self.created_at,
            "last_modified_at": self.last_modified_at,
            "status": self.status,
            "description": self.description,
        }


@dataclass
class KiroToolCall:
    tool_call_id: str
    tool_name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    ts: str = ""
    status: str = "unavailable"  # success | error | denied | unavailable
    is_error: bool = False
    denied: bool = False
    output_preview: str = ""
    exit_code: int | None = None
    path: str | None = None
    command: str | None = None
    is_mcp: bool = False
    mcp_server: str | None = None
    mcp_tool: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "tool_call_id": self.tool_call_id,
            "tool_name": self.tool_name,
            "arguments": self.arguments,
            "ts": self.ts,
            "status": self.status,
            "is_error": self.is_error,
            "denied": self.denied,
            "output_preview": self.output_preview,
            "exit_code": self.exit_code,
            "path": self.path,
            "command": self.command,
            "is_mcp": self.is_mcp,
            "mcp_server": self.mcp_server,
            "mcp_tool": self.mcp_tool,
        }


def _make_tool_call(payload: dict[str, Any], ts: str) -> KiroToolCall:
    tc_id = str(payload.get("toolCallId") or payload.get("tool_call_id") or payload.get("id") or "")
    name = str(payload.get("toolName") or payload.get("tool_name") or payload.get("name") or "")
    raw_args = payload.get("arguments")
    if raw_args is None:
        raw_args = payload.get("input")
    if raw_args is None:
        raw_args = payload.get("args")
    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
            args = parsed if isinstance(parsed, dict) else {"raw": raw_args}
        except json.JSONDecodeError:
            args = {"raw": raw_args}
    elif isinstance(raw_args, dict):
        args = dict(raw_args)
    else:
        args = {}

    mcp_match = _MCP_TOOL_RE.match(name)
    is_mcp = bool(mcp_match)
    mcp_server = mcp_match.group(1) if mcp_match else None
    mcp_tool = mcp_match.group(2) if mcp_match else None

    path = None
    for key in ("path", "file_path", "filePath", "target_path"):
        if isinstance(args.get(key), str) and args[key]:
            path = args[key]
            break

    command = None
    for key in ("command", "cmd"):
        if isinstance(args.get(key), str) and args[key]:
            command = args[key]
            break

    return KiroToolCall(
        tool_call_id=tc_id,
        tool_name=name,
        arguments=args,
        ts=ts,
        path=path,
        command=command,
        is_mcp=is_mcp,
        mcp_server=mcp_server,
        mcp_tool=mcp_tool,
    )


def _apply_tool_result(tc: KiroToolCall, payload: dict[str, Any]) -> None:
    raw_status = str(payload.get("status") or "").strip().lower()
    is_error = bool(payload.get("isError") or payload.get("is_error"))
    if payload.get("success") is False:
        is_error = True
    output = _flatten_text(payload.get("content") if "content" in payload else payload.get("output"))
    exit_code = payload.get("exitCode")
    if exit_code is None:
        exit_code = payload.get("exit_code")
    if isinstance(exit_code, int):
        tc.exit_code = exit_code
        if exit_code != 0:
            is_error = True

    denied = raw_status in DENIED_STATUSES or bool(_DENIED_TEXT_RE.search(output[:400]))
    if denied:
        tc.denied = True
        tc.is_error = True
        tc.status = "denied"
    elif is_error or raw_status in ("error", "failed"):
        tc.is_error = True
        tc.status = "error"
    else:
        tc.status = "success"
    tc.output_preview = output[:4000]


def _normalize_steering_ref(raw: str) -> str:
    """A guidance file as snapshots name it: from the repository, or from the home folder with `~/`."""
    ref = raw.strip()
    if ref.startswith("file://"):
        ref = unquote(ref.removeprefix("file://"))
    if m := re.match(r"(?:/root|/home/[^/]+|/Users/[^/]+)/(\.(?:kiro|agents)/(?:steering|skills)/.*)", ref):
        return f"~/{m[1]}"
    m = re.search(r"(?:^|/)(\.(?:kiro/steering|kiro/skills|agents/skills)/.*)", ref)
    return m[1] if m and not ref.startswith("~/") else ref


def _extract_steering_paths(payload: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for key in ("files", "paths", "documents", "steeringFiles", "steering_files", "steeringDocuments"):
        val = payload.get(key)
        if isinstance(val, list):
            for item in val:
                if isinstance(item, str) and item.strip():
                    found.append(_normalize_steering_ref(item))
                elif isinstance(item, dict):
                    p = item.get("path") or item.get("file") or item.get("id") or item.get("uri") or item.get("name")
                    if isinstance(p, str) and p.strip():
                        found.append(_normalize_steering_ref(p))
    for key in ("file", "path", "filePath", "name"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            found.append(_normalize_steering_ref(val))
    return found


