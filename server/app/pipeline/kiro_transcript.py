"""Native Kiro V3 (@kiro/agent) transcript parser and Tier 0 deterministic signal extractor.

Parses Kiro V3 session directories (`session.json` + `messages.jsonl` + `sub-executions/*.jsonl`)
into structured per-turn records, handling Kiro-specific quirks:
- `user` prompts (and mid-turn `source: "steer"` messages) carry no `executionId` and bind in line order.
- Repeated approval prompts can reuse a record `id`, so deduplication uses `(id, sha256(line)[:12])`.
- `Reasoning` records with text `"..."` represent omitted thinking and are ignored.
- `usage_summary` records Kiro credits and duration rather than raw token counts.
- Unknown record types are counted and ignored so future Kiro releases never break parsing.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import urlparse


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


EDIT_TOOL_NAMES = frozenset({
    "str_replace",
    "write_file",
    "fs_write",
    "create_file",
    "edit_file",
    "delete_file",
    "apply_patch",
    "replace",
})
SHELL_TOOL_NAMES = frozenset({
    "run_command",
    "execute_bash",
    "execute_cmd",
    "execute_pwsh",
    "run_shell_command",
    "bash",
    "shell",
})
DENIED_STATUSES = frozenset({"denied", "rejected", "declined", "cancelled", "canceled"})

_URL_RE = re.compile(r"https?://[^\s'\"<>()]+", re.IGNORECASE)
_HOST_IGNORE = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "example.com"})
_MCP_TOOL_RE = re.compile(r"^mcp_([A-Za-z0-9_-]+?)_(.+)$")
_DEP_INSTALL_RE = re.compile(
    r"(?i)\b(?:pip3?\s+install|uv\s+(?:pip\s+install|add)|poetry\s+add|"
    r"npm\s+(?:i|install|add)|yarn\s+add|pnpm\s+add|cargo\s+add|go\s+get)\s+([^\n;&|]+)"
)
_TEST_CMD_RE = re.compile(
    r"(?i)\b(pytest|python3?\s+-m\s+pytest|unittest|npm\s+(?:run\s+)?test|yarn\s+test|"
    r"pnpm\s+test|vitest|jest|go\s+test|cargo\s+test|mvn\s+test|gradle\s+test)\b([^\n;&|]*)"
)
_SKIP_TEST_RE = re.compile(
    r"(@pytest\.mark\.(skip|xfail)|pytest\.skip\(|\.skip\(|\bxit\(|\bxdescribe\(|@unittest\.skip|t\.Skip\()"
)
_CORRECTION_RE = re.compile(
    r"(?i)(?:^|\b)(no\s*,|that'?s\s+wrong|don'?t\s+do\s+that|do\s+not\s+|instead\s*,|"
    r"revert\s+that|undo\s+that|stop\s+and|you\s+forgot|you\s+missed|wrong\s+|use\s+\S+\s+instead)"
)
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


@dataclass
class KiroDenial:
    tool_call_id: str
    tool_name: str
    target: str
    reason: str
    ts: str = ""
    prompt_count: int = 1

    def as_dict(self) -> dict[str, Any]:
        return {
            "tool_call_id": self.tool_call_id,
            "tool_name": self.tool_name,
            "target": self.target,
            "reason": self.reason,
            "ts": self.ts,
            "prompt_count": self.prompt_count,
        }


@dataclass
class KiroSubagentRun:
    sub_session_id: str
    agent_name: str = ""
    started_at: str = ""
    completed_at: str = ""
    final_output: str = ""
    tool_calls: list[KiroToolCall] = field(default_factory=list)
    assistant_messages: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "sub_session_id": self.sub_session_id,
            "agent_name": self.agent_name,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "final_output": self.final_output,
            "tool_calls": [tc.as_dict() for tc in self.tool_calls],
            "assistant_messages": list(self.assistant_messages),
        }


@dataclass
class KiroEntity:
    kind: str  # mcp_server | host | test | package | command | provider
    canonical_key: str
    detail: str = ""
    failed: bool = False
    failure_count: int = 0
    recovered: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "canonical_key": self.canonical_key,
            "detail": self.detail,
            "failed": self.failed,
            "failure_count": self.failure_count,
            "recovered": self.recovered,
        }


@dataclass
class KiroParsedTurn:
    turn_index: int
    execution_id: str
    started_at: str = ""
    ended_at: str = ""
    stop_reason: str = ""
    is_complete: bool = False
    prompt: str = ""
    mid_turn_steers: list[str] = field(default_factory=list)
    assistant_messages: list[str] = field(default_factory=list)
    reasoning_blocks: list[str] = field(default_factory=list)
    compaction_summaries: list[str] = field(default_factory=list)
    tool_calls: list[KiroToolCall] = field(default_factory=list)
    steering_loaded: list[str] = field(default_factory=list)
    context_injections: list[dict[str, Any]] = field(default_factory=list)
    denials: list[KiroDenial] = field(default_factory=list)
    subagents: list[KiroSubagentRun] = field(default_factory=list)
    tombstones: list[dict[str, Any]] = field(default_factory=list)
    display_errors: list[dict[str, Any]] = field(default_factory=list)
    credits: float | None = None
    duration_ms: int | None = None
    context_usage_pct: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    request_ids: list[str] = field(default_factory=list)
    unknown_record_types: list[str] = field(default_factory=list)

    @property
    def checkpoint_reverted(self) -> bool:
        return any(t.get("kind") == "checkpoint_revert" for t in self.tombstones)

    @property
    def cancelled(self) -> bool:
        return self.stop_reason.lower() in ("cancelled", "canceled", "interrupted", "aborted")

    def searchable_texts(self) -> list[str]:
        """All verbatim text eligible for quote verification against this turn."""
        texts: list[str] = []
        if self.prompt:
            texts.append(self.prompt)
        texts.extend(self.mid_turn_steers)
        texts.extend(self.assistant_messages)
        texts.extend(self.reasoning_blocks)
        for d in self.denials:
            if d.reason:
                texts.append(d.reason)
            if d.target:
                texts.append(d.target)
        for tc in self.tool_calls:
            if tc.command:
                texts.append(tc.command)
            if tc.path:
                texts.append(tc.path)
            if tc.output_preview:
                texts.append(tc.output_preview)
            for v in tc.arguments.values():
                if isinstance(v, str) and v:
                    texts.append(v)
        for sub in self.subagents:
            if sub.final_output:
                texts.append(sub.final_output)
            texts.extend(sub.assistant_messages)
        return texts

    def as_dict(self) -> dict[str, Any]:
        return {
            "turn_index": self.turn_index,
            "execution_id": self.execution_id,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "stop_reason": self.stop_reason,
            "is_complete": self.is_complete,
            "prompt": self.prompt,
            "mid_turn_steers": list(self.mid_turn_steers),
            "assistant_messages": list(self.assistant_messages),
            "reasoning_blocks": list(self.reasoning_blocks),
            "compaction_summaries": list(self.compaction_summaries),
            "tool_calls": [tc.as_dict() for tc in self.tool_calls],
            "steering_loaded": list(self.steering_loaded),
            "context_injections": list(self.context_injections),
            "denials": [d.as_dict() for d in self.denials],
            "subagents": [s.as_dict() for s in self.subagents],
            "tombstones": list(self.tombstones),
            "display_errors": list(self.display_errors),
            "credits": self.credits,
            "duration_ms": self.duration_ms,
            "context_usage_pct": self.context_usage_pct,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "request_ids": list(self.request_ids),
            "unknown_record_types": list(self.unknown_record_types),
            "checkpoint_reverted": self.checkpoint_reverted,
            "cancelled": self.cancelled,
        }


@dataclass
class KiroParsedSession:
    meta: KiroSessionMeta
    turns: list[KiroParsedTurn] = field(default_factory=list)
    malformed_lines: int = 0
    duplicate_records_skipped: int = 0
    unknown_record_types: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "meta": self.meta.as_dict(),
            "turns": [t.as_dict() for t in self.turns],
            "malformed_lines": self.malformed_lines,
            "duplicate_records_skipped": self.duplicate_records_skipped,
            "unknown_record_types": list(self.unknown_record_types),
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
    ref = raw.strip().removeprefix("file://")
    idx = ref.find(".kiro/steering/")
    if idx != -1:
        return ref[idx:]
    return ref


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


def _parse_subagent_lines(sub_id: str, lines: list[str | dict[str, Any]]) -> KiroSubagentRun:
    run = KiroSubagentRun(sub_session_id=sub_id)
    seen: set[str] = set()
    calls_by_id: dict[str, KiroToolCall] = {}
    for entry in lines:
        raw_line: str | None = None
        if isinstance(entry, str):
            raw_line = entry
            if not entry.strip():
                continue
            try:
                raw = json.loads(entry)
            except json.JSONDecodeError:
                continue
        elif isinstance(entry, dict):
            raw = entry
        else:
            continue
        if not isinstance(raw, dict):
            continue
        raw = sanitize_for_pg(raw)
        dkey = record_dedupe_key(raw, raw_line)
        if dkey in seen:
            continue
        seen.add(dkey)
        rec_type, ts, payload = _unwrap_record(raw)
        if rec_type == "tool_call":
            tc = _make_tool_call(payload, ts)
            run.tool_calls.append(tc)
            if tc.tool_call_id:
                calls_by_id[tc.tool_call_id] = tc
        elif rec_type == "tool_result":
            tc_id = str(payload.get("toolCallId") or payload.get("tool_call_id") or "")
            tc = calls_by_id.get(tc_id)
            if tc is not None:
                _apply_tool_result(tc, payload)
        elif rec_type == "assistant":
            op = str(payload.get("operationType") or "Say")
            text = _flatten_text(payload.get("content")).strip()
            if op == "Say" and text:
                run.assistant_messages.append(text)
    if run.assistant_messages and not run.final_output:
        run.final_output = run.assistant_messages[-1]
    return run


def parse_kiro_session(
    *,
    session_meta: dict[str, Any] | None,
    lines: list[str | dict[str, Any]],
    sub_executions: dict[str, list[str | dict[str, Any]]] | None = None,
    start_turn_index: int = 1,
) -> KiroParsedSession:
    """Parse Kiro V3 `session.json`, `messages.jsonl` lines, and optional `sub-executions/*.jsonl`."""
    meta = KiroSessionMeta.from_dict(session_meta)
    parsed = KiroParsedSession(meta=meta)
    seen_records: set[str] = set()
    sub_map = sub_executions or {}

    turns: list[KiroParsedTurn] = []
    turns_by_exec: dict[str, KiroParsedTurn] = {}
    tool_calls_by_turn: dict[str, dict[str, KiroToolCall]] = {}
    pending_prompts_by_tc: dict[str, int] = Counter()
    denial_tc_ids_by_turn: dict[str, set[str]] = {}
    subagents_by_turn: dict[str, dict[str, KiroSubagentRun]] = {}

    # Records that appear before their `turn_start` (such as `user` prompts) wait here.
    pending_before_turn: list[tuple[str, str, dict[str, Any]]] = []
    current_turn: KiroParsedTurn | None = None

    def _ensure_turn(exec_id: str, ts: str) -> KiroParsedTurn:
        nonlocal current_turn
        if exec_id in turns_by_exec:
            current_turn = turns_by_exec[exec_id]
            return current_turn
        turn = KiroParsedTurn(
            turn_index=start_turn_index + len(turns),
            execution_id=exec_id,
            started_at=ts,
        )
        turns.append(turn)
        turns_by_exec[exec_id] = turn
        tool_calls_by_turn[exec_id] = {}
        denial_tc_ids_by_turn[exec_id] = set()
        subagents_by_turn[exec_id] = {}
        current_turn = turn
        return turn

    def _apply_record(turn: KiroParsedTurn, rec_type: str, ts: str, payload: dict[str, Any]) -> None:
        exec_id = turn.execution_id
        calls = tool_calls_by_turn[exec_id]
        denial_ids = denial_tc_ids_by_turn[exec_id]
        subs = subagents_by_turn[exec_id]

        if rec_type == "user":
            text = _flatten_text(payload.get("content")).strip()
            source = str(payload.get("source") or "").strip().lower()
            synth_reason = payload.get("syntheticUserMessageReason")
            if synth_reason:
                turn.context_injections.append({
                    "kind": "synthetic_user_message",
                    "reason": str(synth_reason),
                    "text": text[:1000],
                    "ts": ts,
                })
            elif payload.get("steeringClearedIds"):
                return
            elif source == "steer":
                if text:
                    turn.mid_turn_steers.append(text)
            elif text:
                turn.prompt = f"{turn.prompt}\n{text}".strip() if turn.prompt else text
        elif rec_type == "turn_start":
            if ts and not turn.started_at:
                turn.started_at = ts
        elif rec_type == "turn_end":
            turn.is_complete = True
            turn.ended_at = ts or turn.ended_at
            turn.stop_reason = str(payload.get("stopReason") or payload.get("stop_reason") or "end_turn")
            if turn.duration_ms is None:
                turn.duration_ms = _parse_iso_ms(turn.started_at, turn.ended_at)
        elif rec_type == "assistant":
            op = str(payload.get("operationType") or "Say")
            text = _flatten_text(payload.get("content")).strip()
            if op == "Reasoning":
                # Kiro writes literal "..." when thinking text was not retained.
                if text and text != "...":
                    turn.reasoning_blocks.append(text)
            elif op == "Summary":
                if text:
                    turn.compaction_summaries.append(text)
            elif text:
                turn.assistant_messages.append(text)
        elif rec_type == "tool_call":
            tc = _make_tool_call(payload, ts)
            turn.tool_calls.append(tc)
            if tc.tool_call_id:
                calls[tc.tool_call_id] = tc
        elif rec_type == "tool_result":
            tc_id = str(payload.get("toolCallId") or payload.get("tool_call_id") or "")
            tc = calls.get(tc_id)
            if tc is not None:
                _apply_tool_result(tc, payload)
                if tc.denied and tc_id not in denial_ids:
                    denial_ids.add(tc_id)
                    turn.denials.append(KiroDenial(
                        tool_call_id=tc_id,
                        tool_name=tc.tool_name,
                        target=(tc.command or tc.path or tc.tool_name)[:300],
                        reason=tc.output_preview[:300],
                        ts=ts,
                        prompt_count=max(1, pending_prompts_by_tc.get(tc_id, 1)),
                    ))
        elif rec_type == "steering_inclusion":
            for path in _extract_steering_paths(payload):
                if path not in turn.steering_loaded:
                    turn.steering_loaded.append(path)
        elif rec_type in ("session_start", "agent_note", "ContextualHookInvoked"):
            entry: dict[str, Any] = {"kind": rec_type, "ts": ts}
            if rec_type == "session_start":
                if payload.get("agentType"):
                    entry["agent_type"] = str(payload["agentType"])
                entry["has_system_prompt"] = bool(
                    payload.get("systemPrompt") or payload.get("system_prompt") or payload.get("content")
                )
                for spath in _extract_steering_paths(payload):
                    if spath not in turn.steering_loaded:
                        turn.steering_loaded.append(spath)
            else:
                text = _flatten_text(payload.get("content") or payload.get("output") or payload.get("note"))
                if text:
                    entry["text"] = text[:1000]
            turn.context_injections.append(entry)
        elif rec_type == "session_event":
            # Normal Kiro V3 lifecycle events (e.g. session_pause); ignore silently.
            return
        elif rec_type == "pending_interaction":
            tc_id = str(payload.get("toolCallId") or payload.get("tool_call_id") or "")
            if tc_id:
                pending_prompts_by_tc[tc_id] += 1
        elif rec_type == "interaction_resolved":
            decision = str(payload.get("decision") or payload.get("outcome") or "").strip().lower()
            if decision in DENIED_STATUSES or decision == "deny":
                tc_id = str(payload.get("toolCallId") or payload.get("tool_call_id") or "")
                tc = calls.get(tc_id)
                tool_name = tc.tool_name if tc else str(payload.get("toolName") or "")
                target = (tc.command or tc.path or tool_name) if tc else str(payload.get("command") or tool_name)
                reason = str(payload.get("reason") or payload.get("message") or "Denied by user")
                if tc_id not in denial_ids:
                    if tc_id:
                        denial_ids.add(tc_id)
                    turn.denials.append(KiroDenial(
                        tool_call_id=tc_id,
                        tool_name=tool_name,
                        target=target[:300],
                        reason=reason[:400],
                        ts=ts,
                        prompt_count=max(1, pending_prompts_by_tc.get(tc_id, 1)),
                    ))
        elif rec_type == "sub_agent_start":
            sub_id = str(payload.get("subSessionId") or payload.get("sub_session_id") or payload.get("id") or "")
            if sub_id:
                run = subs.get(sub_id)
                if run is None:
                    run = (
                        _parse_subagent_lines(sub_id, sub_map[sub_id])
                        if sub_id in sub_map
                        else KiroSubagentRun(sub_session_id=sub_id)
                    )
                    subs[sub_id] = run
                    turn.subagents.append(run)
                run.agent_name = str(payload.get("subAgentName") or payload.get("agentName") or run.agent_name)
                run.started_at = ts or run.started_at
        elif rec_type == "sub_agent_complete":
            sub_id = str(payload.get("subSessionId") or payload.get("sub_session_id") or payload.get("id") or "")
            if sub_id:
                run = subs.get(sub_id)
                if run is None:
                    run = (
                        _parse_subagent_lines(sub_id, sub_map[sub_id])
                        if sub_id in sub_map
                        else KiroSubagentRun(sub_session_id=sub_id)
                    )
                    subs[sub_id] = run
                    turn.subagents.append(run)
                run.agent_name = str(payload.get("subAgentName") or payload.get("agentName") or run.agent_name)
                run.completed_at = ts or run.completed_at
                out = _flatten_text(payload.get("content") or payload.get("output")).strip()
                if out:
                    run.final_output = out
        elif rec_type == "tombstone":
            turn.tombstones.append({
                "kind": str(payload.get("kind") or "unknown"),
                "effective_from": payload.get("effectiveFromMessageId"),
                "ts": ts,
            })
        elif rec_type == "session_metadata":
            key = str(payload.get("key") or "")
            if key == "contextUsage":
                val = payload.get("value")
                pct = val.get("usagePercentage") if isinstance(val, dict) else val
                if isinstance(pct, (int, float)):
                    pct_f = round(float(pct), 2)
                    if turn.context_usage_pct is None or pct_f > turn.context_usage_pct:
                        turn.context_usage_pct = pct_f
            elif key == "displayError" or "displayError" in payload:
                val = payload.get("value") if key == "displayError" else payload.get("displayError")
                if isinstance(val, dict):
                    turn.display_errors.append({
                        "error_type": str(val.get("errorType") or val.get("type") or "api_error"),
                        "message": str(val.get("message") or val)[:400],
                        "ts": ts,
                    })
                else:
                    turn.display_errors.append({
                        "error_type": "api_error",
                        "message": str(val)[:400],
                        "ts": ts,
                    })
        elif rec_type == "usage_summary":
            raw_credits = payload.get("credits")
            if isinstance(raw_credits, (int, float)):
                turn.credits = float(raw_credits)
            else:
                summaries = payload.get("promptTurnSummaries")
                if isinstance(summaries, list):
                    credit_sum = 0.0
                    found_credit = False
                    for item in summaries:
                        if not isinstance(item, dict):
                            continue
                        unit = str(item.get("unit") or item.get("unitPlural") or "").lower()
                        val = item.get("usage")
                        if isinstance(val, (int, float)) and ("credit" in unit or not unit):
                            credit_sum += float(val)
                            found_credit = True
                    if found_credit:
                        turn.credits = credit_sum
            raw_dur = payload.get("elapsedTimeMs")
            if raw_dur is None:
                raw_dur = payload.get("durationMs")
            if raw_dur is None and isinstance(payload.get("elapsedTime"), (int, float)):
                # Kiro 3.10.3 emits integer milliseconds in `elapsedTime`; older fixtures may emit fractional seconds.
                val = float(payload["elapsedTime"])
                raw_dur = int(val * 1000) if isinstance(payload["elapsedTime"], float) and val < 1000 else int(val)
            if isinstance(raw_dur, (int, float)):
                turn.duration_ms = int(raw_dur)
            if isinstance(payload.get("inputTokens"), int):
                turn.input_tokens = payload["inputTokens"]
            if isinstance(payload.get("outputTokens"), int):
                turn.output_tokens = payload["outputTokens"]
            reqs = payload.get("requestIds") or payload.get("request_ids")
            if isinstance(reqs, list):
                turn.request_ids = [str(r) for r in reqs if r]
        elif rec_type:
            if rec_type not in turn.unknown_record_types:
                turn.unknown_record_types.append(rec_type)
            if rec_type not in parsed.unknown_record_types:
                parsed.unknown_record_types.append(rec_type)

    for entry in lines:
        raw_line: str | None = None
        if isinstance(entry, str):
            raw_line = entry
            if not entry.strip():
                continue
            try:
                raw = json.loads(entry)
            except json.JSONDecodeError:
                parsed.malformed_lines += 1
                continue
        elif isinstance(entry, dict):
            raw = entry
        else:
            parsed.malformed_lines += 1
            continue

        if not isinstance(raw, dict):
            parsed.malformed_lines += 1
            continue
        raw = sanitize_for_pg(raw)

        dkey = record_dedupe_key(raw, raw_line)
        if dkey in seen_records:
            parsed.duplicate_records_skipped += 1
            continue
        seen_records.add(dkey)

        rec_type, ts, payload = _unwrap_record(raw)
        exec_id = str(payload.get("executionId") or raw.get("executionId") or "")

        if rec_type == "user":
            source = str(payload.get("source") or "").strip().lower()
            is_mid_turn = (
                source == "steer"
                or bool(payload.get("syntheticUserMessageReason"))
                or bool(payload.get("steeringClearedIds"))
            )
            if is_mid_turn and current_turn is not None and not current_turn.is_complete:
                _apply_record(current_turn, rec_type, ts, payload)
            elif exec_id:
                turn = _ensure_turn(exec_id, ts)
                _apply_record(turn, rec_type, ts, payload)
            else:
                pending_before_turn.append((rec_type, ts, payload))
            continue

        if exec_id:
            turn = _ensure_turn(exec_id, ts)
            if pending_before_turn:
                for p_type, p_ts, p_payload in pending_before_turn:
                    _apply_record(turn, p_type, p_ts, p_payload)
                pending_before_turn.clear()
            _apply_record(turn, rec_type, ts, payload)
            continue

        if current_turn is not None and not current_turn.is_complete:
            _apply_record(current_turn, rec_type, ts, payload)
        else:
            pending_before_turn.append((rec_type, ts, payload))

    parsed.turns = turns
    return parsed


def slice_completed_turns(raw_lines: list[str]) -> tuple[list[list[str]], list[str]]:
    """Split raw JSONL lines into `(completed_turn_chunks, trailing_incomplete_lines)`.

    Each chunk ends at a `turn_end` record and includes any `user` prompt or pre-turn records
    that immediately preceded its `turn_start`. Lines after the last `turn_end` stay in the
    trailing buffer until that turn finishes.
    """
    chunks: list[list[str]] = []
    buf: list[str] = []
    for line in raw_lines:
        if not line.strip():
            continue
        buf.append(line)
        try:
            raw = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(raw, dict):
            rec_type, _, _ = _unwrap_record(raw)
            if rec_type == "turn_end":
                chunks.append(buf)
                buf = []
    return chunks, buf


def _extract_hosts(text: str) -> list[str]:
    hosts: list[str] = []
    for url in _URL_RE.findall(text or ""):
        try:
            host = (urlparse(url).hostname or "").lower().strip(".")
        except ValueError:
            continue
        if host and host not in _HOST_IGNORE and host not in hosts:
            hosts.append(host)
    return hosts


def _extract_packages(command: str) -> list[str]:
    pkgs: list[str] = []
    for m in _DEP_INSTALL_RE.finditer(command or ""):
        for tok in m.group(1).split():
            if tok.startswith(("-", ".")) or "/" in tok:
                continue
            name = re.split(r"[=<>~!@]", tok)[0].strip().lower()
            if name and name not in pkgs:
                pkgs.append(name)
    return pkgs


def extract_tier0_signals(
    turn: KiroParsedTurn,
    *,
    available_skills: list[str] | None = None,
    prev_context_usage_pct: float | None = None,
) -> dict[str, Any]:
    """Compute zero-LLM deterministic signals, entity keys, context telemetry, and Tier 1 gating."""
    tool_stats: dict[str, dict[str, int]] = {}
    edited_files: list[str] = []
    shell_commands: list[str] = []
    entities: dict[tuple[str, str], KiroEntity] = {}
    flags: list[dict[str, str]] = []
    error_targets: Counter[str] = Counter()

    def _add_entity(kind: str, key: str, detail: str = "", failed: bool = False) -> None:
        k = (kind, key)
        if k not in entities:
            entities[k] = KiroEntity(
                kind=kind,
                canonical_key=key,
                detail=detail[:200],
                failed=failed,
                failure_count=1 if failed else 0,
                recovered=False,
            )
        else:
            ent = entities[k]
            if failed:
                ent.failed = True
                ent.failure_count += 1
                ent.recovered = False
                if detail and not ent.detail:
                    ent.detail = detail[:200]
            elif ent.failed:
                # A subsequent call on the exact same entity succeeded in the same turn (e.g. red -> green TDD).
                ent.recovered = True

    all_calls = list(turn.tool_calls)
    for sub in turn.subagents:
        all_calls.extend(sub.tool_calls)

    total_tool_output_chars = 0
    for tc in all_calls:
        total_tool_output_chars += len(tc.output_preview or "")
        row = tool_stats.setdefault(tc.tool_name or "unknown", {"calls": 0, "errors": 0})
        row["calls"] += 1
        if tc.is_error:
            row["errors"] += 1

        if tc.tool_name in EDIT_TOOL_NAMES and tc.path and tc.path not in edited_files:
            edited_files.append(tc.path)
            if "test" in tc.path.lower():
                arg_text = " ".join(str(v) for v in tc.arguments.values() if isinstance(v, str))
                if _SKIP_TEST_RE.search(arg_text):
                    flags.append({"flag": "skipped_test", "detail": tc.path})

        if tc.is_mcp and tc.mcp_server:
            _add_entity(
                "mcp_server",
                f"mcp:{tc.mcp_server.lower()}",
                detail=tc.tool_name,
                failed=tc.is_error,
            )

        if tc.command:
            shell_commands.append(tc.command)
            for pkg in _extract_packages(tc.command):
                _add_entity("package", f"pkg:{pkg}", detail=tc.command, failed=tc.is_error)
                flags.append({"flag": "new_dependency", "detail": pkg})
            test_m = _TEST_CMD_RE.search(tc.command)
            if test_m:
                runner = test_m.group(1).strip().lower()
                rest = test_m.group(2).strip().split()
                target = next((tok for tok in rest if not tok.startswith("-")), runner)
                _add_entity("test", f"test:{target}", detail=tc.command, failed=tc.is_error)
            else:
                binary = tc.command.strip().split()[0].lower() if tc.command.strip() else "shell"
                if tc.is_error or ("command", f"cmd:{binary}") in entities:
                    _add_entity("command", f"cmd:{binary}", detail=tc.command, failed=tc.is_error)

        blob = f"{tc.command or ''} {tc.output_preview} {json.dumps(tc.arguments, default=str)}"
        for host in _extract_hosts(blob):
            _add_entity("host", f"host:{host}", detail=tc.output_preview or tc.tool_name, failed=tc.is_error)

        if tc.is_error and not tc.denied:
            sig_target = f"{tc.tool_name}:{tc.mcp_server or tc.command or tc.path or ''}"
            error_targets[sig_target] += 1

    retry_loops = [
        {"target": target, "failures": count}
        for target, count in error_targets.items()
        if count >= 2
    ]

    for err in turn.display_errors:
        err_type = str(err.get("error_type") or "api_error").lower()
        _add_entity("provider", f"provider:{err_type}", detail=str(err.get("message") or ""), failed=True)

    failed_calls = sum(1 for tc in all_calls if tc.is_error)
    compaction_count = len(turn.compaction_summaries)
    context_delta: float | None = None
    if turn.context_usage_pct is not None and prev_context_usage_pct is not None:
        context_delta = round(turn.context_usage_pct - prev_context_usage_pct, 2)

    if turn.context_usage_pct is not None and turn.context_usage_pct >= 65.0:
        flags.append({"flag": "context_high", "detail": f"Context window at {turn.context_usage_pct:.1f}%"})
    if compaction_count > 0:
        flags.append({"flag": "context_compacted", "detail": f"{compaction_count} compaction(s) in turn"})
    if context_delta is not None and context_delta >= 20.0:
        flags.append({"flag": "context_spike", "detail": f"Context jumped +{context_delta:.1f}% in one turn"})
    if turn.cancelled:
        flags.append({"flag": "cancelled_turn", "detail": turn.stop_reason})
    if turn.checkpoint_reverted:
        flags.append({"flag": "checkpoint_revert", "detail": "User reverted to an earlier checkpoint"})
    if turn.denials:
        flags.append({"flag": "permission_denied", "detail": f"{len(turn.denials)} tool denial(s)"})
    if retry_loops:
        flags.append({"flag": "retry_loop", "detail": retry_loops[0]["target"][:120]})
    if failed_calls > 0:
        flags.append({"flag": "tool_error", "detail": f"{failed_calls} failed tool call(s)"})
    if turn.display_errors:
        flags.append({"flag": "display_error", "detail": turn.display_errors[0].get("error_type", "")})
    if turn.mid_turn_steers:
        flags.append({"flag": "mid_turn_steer", "detail": turn.mid_turn_steers[0][:120]})
    if turn.prompt and _CORRECTION_RE.search(turn.prompt):
        flags.append({"flag": "correction_heuristic", "detail": turn.prompt[:120]})

    # Deduplicate flags by (flag, detail)
    unique_flags: list[dict[str, str]] = []
    seen_flags: set[tuple[str, str]] = set()
    for fl in flags:
        fk = (fl["flag"], fl["detail"])
        if fk not in seen_flags:
            seen_flags.add(fk)
            unique_flags.append(fl)

    # Tier 1 gating: run when the turn did durable work, hit a signal, or experienced context pressure.
    llm_reasons: list[str] = []
    if edited_files:
        llm_reasons.append("code_edited")
    if turn.denials:
        llm_reasons.append("permission_denied")
    if turn.checkpoint_reverted:
        llm_reasons.append("checkpoint_revert")
    if turn.mid_turn_steers:
        llm_reasons.append("mid_turn_steer")
    if retry_loops or failed_calls > 0 or turn.display_errors:
        llm_reasons.append("friction_signal")
    if any(f["flag"] == "correction_heuristic" for f in unique_flags):
        llm_reasons.append("correction_prompt")
    if any(f["flag"] in ("context_high", "context_compacted", "context_spike") for f in unique_flags):
        llm_reasons.append("context_pressure")
    # Note: skill usage evaluation runs holistically at Tier 2 (session collation), not per-turn.
    _ = available_skills

    return {
        "tool_stats": tool_stats,
        "total_tool_calls": len(all_calls),
        "failed_tool_calls": failed_calls,
        "retry_loops": retry_loops,
        "edited_files": edited_files,
        "shell_commands": shell_commands,
        "entities": [e.as_dict() for e in entities.values()],
        "flags": unique_flags,
        "credits": turn.credits,
        "duration_ms": turn.duration_ms,
        "context_usage_pct": turn.context_usage_pct,
        "context_delta_pct": context_delta,
        "compaction_count": compaction_count,
        "total_tool_output_chars": total_tool_output_chars,
        "should_run_llm": bool(llm_reasons),
        "llm_reasons": llm_reasons,
    }
