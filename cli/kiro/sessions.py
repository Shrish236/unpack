"""Kiro V3 session discovery, repo segregation, anti-recursion checks, and incremental turn slicing."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cli.git_info import GitError, get_repo_ref, get_repo_root
from server.app.pipeline.kiro_transcript import KiroSessionMeta, slice_completed_turns

_UNPACK_YML_CAPTURE_RE = re.compile(r"^\s*capture\s*:\s*(off|metadata|full)\s*$", re.IGNORECASE)


def get_kiro_home(override: Path | None = None) -> Path:
    """Return the Kiro root directory (~/.kiro). Kiro V3 stores sessions under ~/.kiro/sessions."""
    if override is not None:
        return override.expanduser()
    env = os.environ.get("UNPACK_KIRO_DIR")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".kiro"


def get_unpack_state_dir(override: Path | None = None) -> Path:
    """Return Unpack's local state directory (~/.local/state/unpack) for cursors, spool, and eval-stage."""
    if override is not None:
        return override.expanduser()
    env = os.environ.get("UNPACK_STATE_DIR")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".local" / "state" / "unpack"


def is_internal_eval_path(workspace_path: str | Path, state_dir: Path | None = None) -> bool:
    """Anti-recursion guard: True when a Kiro session belongs to Unpack's own headless evaluator."""
    root = Path(os.path.realpath(str(get_unpack_state_dir(state_dir))))
    try:
        candidate = Path(os.path.realpath(str(Path(workspace_path).expanduser())))
    except OSError:
        return False
    return candidate == root or root in candidate.parents


@dataclass(frozen=True)
class KiroSessionDir:
    session_id: str
    session_dir: Path
    session_json: Path
    messages_jsonl: Path
    sub_executions_dir: Path
    meta: KiroSessionMeta


def read_session_meta(session_json: Path) -> KiroSessionMeta | None:
    """Read `session.json` safely, returning None if it is mid-write or invalid."""
    try:
        data = json.loads(session_json.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    return KiroSessionMeta.from_dict(data)


def discover_v3_sessions(kiro_dir: Path | None = None) -> tuple[list[KiroSessionDir], int]:
    """Find all Kiro V3 session directories under `<kiro_dir>/sessions/*/sess_*`.

    Returns `(sessions, legacy_v2_count)` where `legacy_v2_count` counts pre-V3 files under
    `sessions/cli/*.jsonl` so the caller can warn the user clearly if needed.
    """
    base = get_kiro_home(kiro_dir) / "sessions"
    if not base.is_dir():
        return [], 0

    legacy_v2_count = 0
    cli_legacy = base / "cli"
    if cli_legacy.is_dir():
        legacy_v2_count = sum(1 for p in cli_legacy.glob("*.jsonl") if p.is_file())

    found: list[KiroSessionDir] = []
    for ws_dir in sorted(base.iterdir()):
        if not ws_dir.is_dir() or ws_dir.name == "cli":
            continue
        for sess_dir in sorted(ws_dir.iterdir()):
            if not sess_dir.is_dir() or not sess_dir.name.startswith("sess_"):
                continue
            session_json = sess_dir / "session.json"
            messages_jsonl = sess_dir / "messages.jsonl"
            if not session_json.is_file() or not messages_jsonl.is_file():
                continue
            meta = read_session_meta(session_json)
            if meta is None:
                continue
            sid = meta.session_id or sess_dir.name
            found.append(KiroSessionDir(
                session_id=sid,
                session_dir=sess_dir,
                session_json=session_json,
                messages_jsonl=messages_jsonl,
                sub_executions_dir=sess_dir / "sub-executions",
                meta=meta,
            ))

    found.sort(key=lambda s: s.messages_jsonl.stat().st_mtime, reverse=True)
    return found, legacy_v2_count


def resolve_repo_for_workspace(
    workspace_paths: list[str],
) -> tuple[Path | None, dict[str, Any] | None]:
    """Resolve the git repo root and canonical RepoRef (`owner`, `name`, `remote_url`) for a session."""
    for raw_path in workspace_paths:
        p = Path(raw_path).expanduser()
        if not p.exists():
            continue
        target = p if p.is_dir() else p.parent
        try:
            repo_root = get_repo_root(target)
        except GitError:
            continue
        return repo_root, get_repo_ref(repo_root)
    return None, None


def read_unpack_yml_mode(repo_root: Path) -> str | None:
    """Read optional `.unpack.yml` capture mode (`off` | `metadata` | `full`)."""
    cfg = repo_root / ".unpack.yml"
    if not cfg.is_file():
        return None
    try:
        for line in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
            m = _UNPACK_YML_CAPTURE_RE.match(line)
            if m:
                return m.group(1).lower()
    except OSError:
        return None
    return None


def _referenced_sub_ids(lines: list[str]) -> list[str]:
    sub_ids: list[str] = []
    for line in lines:
        try:
            raw = json.loads(line)
        except json.JSONDecodeError:
            continue
        payload = raw.get("payload") if isinstance(raw, dict) and isinstance(raw.get("payload"), dict) else raw
        if not isinstance(payload, dict):
            continue
        if payload.get("type") in ("sub_agent_start", "sub_agent_complete"):
            sid = str(payload.get("subSessionId") or payload.get("sub_session_id") or "")
            if sid and sid not in sub_ids:
                sub_ids.append(sid)
    return sub_ids


def _load_sub_executions(sub_dir: Path, sub_ids: list[str]) -> dict[str, list[str]]:
    if not sub_ids or not sub_dir.is_dir():
        return {}
    out: dict[str, list[str]] = {}
    for sid in sub_ids:
        path = sub_dir / f"{sid}.jsonl"
        if path.is_file():
            try:
                out[sid] = [
                    ln for ln in path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()
                ]
            except OSError:
                continue
    return out


@dataclass
class TurnExtractResult:
    turn_chunks: list[dict[str, Any]]
    new_byte_offset: int
    next_turn_index: int


def extract_new_turn_chunks(
    session: KiroSessionDir,
    *,
    byte_offset: int = 0,
    next_turn_index: int = 1,
) -> TurnExtractResult:
    """Read newly appended bytes from `messages.jsonl` and slice only completed turns (`turn_end`).

    `new_byte_offset` advances strictly to the byte immediately after the last completed `turn_end`
    line so an in-progress turn is re-read cleanly on the next poll without losing prompts or
    splitting records across chunks.
    """
    try:
        file_size = session.messages_jsonl.stat().st_size
    except OSError:
        return TurnExtractResult([], byte_offset, next_turn_index)

    # File truncated/rotated: reset offset safely
    start_offset = 0 if byte_offset > file_size else max(0, byte_offset)
    if file_size == start_offset:
        return TurnExtractResult([], start_offset, next_turn_index)

    try:
        with session.messages_jsonl.open("rb") as fh:
            fh.seek(start_offset)
            raw_bytes = fh.read()
    except OSError:
        return TurnExtractResult([], start_offset, next_turn_index)

    # Only process complete newline-terminated lines so we never cut a line mid-write.
    last_nl = raw_bytes.rfind(b"\n")
    if last_nl == -1:
        return TurnExtractResult([], start_offset, next_turn_index)

    complete_bytes = raw_bytes[: last_nl + 1]
    raw_byte_lines = complete_bytes.splitlines(keepends=True)
    decoded_lines = [b.decode("utf-8", errors="replace").rstrip("\r\n") for b in raw_byte_lines]

    chunks, remainder = slice_completed_turns(decoded_lines)
    if not chunks:
        return TurnExtractResult([], start_offset, next_turn_index)

    # Calculate exact byte offset consumed by all completed turns (excluding trailing incomplete lines).
    consumed_line_count = len(decoded_lines) - len(remainder)
    # Count non-empty lines matched by slice_completed_turns accurately by walking raw_byte_lines.
    bytes_consumed = 0
    non_empty_needed = sum(len(c) for c in chunks)
    non_empty_seen = 0
    for bline in raw_byte_lines:
        if non_empty_seen >= non_empty_needed:
            break
        bytes_consumed += len(bline)
        if bline.strip():
            non_empty_seen += 1
    _ = consumed_line_count

    results: list[dict[str, Any]] = []
    cur_idx = next_turn_index
    for chunk_lines in chunks:
        sub_ids = _referenced_sub_ids(chunk_lines)
        subs = _load_sub_executions(session.sub_executions_dir, sub_ids)
        results.append({
            "turn_index": cur_idx,
            "lines": chunk_lines,
            "sub_executions": subs,
        })
        cur_idx += 1

    return TurnExtractResult(
        turn_chunks=results,
        new_byte_offset=start_offset + bytes_consumed,
        next_turn_index=cur_idx,
    )
