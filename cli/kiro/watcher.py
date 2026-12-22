"""Read-only background watcher, atomic cursor state, offline spool, and turn transport for Kiro V3."""

from __future__ import annotations

import fcntl
import gzip
import json
import os
import platform
import signal
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cli import __version__
from cli.config import DEFAULT_SERVER_URL, DEFAULT_TIMEOUT_S
from cli.transport import IngestError, is_local_url
from unpack_core.kiro_transcript import extract_tier0_signals, parse_kiro_session
from unpack_core.secrets import SecretScanner
from unpack_core.snapshot import capture_workspace_snapshot

from .sessions import (
    KiroSessionDir,
    discover_v3_sessions,
    extract_new_turn_chunks,
    get_kiro_home,
    get_unpack_state_dir,
    is_internal_eval_path,
    read_unpack_yml_mode,
    resolve_repo_for_workspace,
)

DEFAULT_POLL_SECONDS = 3.0


def get_kiro_config_path(override: Path | None = None) -> Path:
    if override is not None:
        return override.expanduser()
    env = os.environ.get("UNPACK_KIRO_CONFIG_PATH")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".config" / "unpack" / "kiro.json"


@dataclass(frozen=True)
class KiroWatcherConfig:
    server_url: str = DEFAULT_SERVER_URL
    token: str | None = None
    poll_seconds: float = DEFAULT_POLL_SECONDS
    timeout_s: float = DEFAULT_TIMEOUT_S
    kiro_dir: Path | None = None
    state_dir: Path | None = None


def save_kiro_config(
    *,
    server_url: str,
    token: str | None = None,
    poll_seconds: float = DEFAULT_POLL_SECONDS,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    config_path: Path | None = None,
) -> Path:
    path = get_kiro_config_path(config_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {
        "server_url": server_url.rstrip("/"),
        "poll_seconds": float(poll_seconds),
        "timeout_s": float(timeout_s),
    }
    if token:
        data["token"] = token
    _atomic_write_text(path, json.dumps(data, indent=2, sort_keys=True) + "\n", mode=0o600)
    return path


def load_kiro_config(
    *,
    server_override: str | None = None,
    token_override: str | None = None,
    poll_override: float | None = None,
    timeout_override: float | None = None,
    kiro_dir_override: Path | None = None,
    state_dir_override: Path | None = None,
    config_path: Path | None = None,
) -> KiroWatcherConfig:
    path = get_kiro_config_path(config_path)
    stored: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                stored = loaded
        except (OSError, json.JSONDecodeError):
            stored = {}

    server_url = (
        server_override
        or os.environ.get("UNPACK_SERVER")
        or stored.get("server_url")
        or DEFAULT_SERVER_URL
    ).rstrip("/")
    token = token_override or os.environ.get("UNPACK_TOKEN") or stored.get("token") or None
    poll_seconds = float(
        poll_override
        if poll_override is not None
        else stored.get("poll_seconds", DEFAULT_POLL_SECONDS)
    )
    timeout_s = float(
        timeout_override
        if timeout_override is not None
        else os.environ.get("UNPACK_TIMEOUT") or stored.get("timeout_s", DEFAULT_TIMEOUT_S)
    )
    return KiroWatcherConfig(
        server_url=server_url,
        token=token,
        poll_seconds=max(0.5, poll_seconds),
        timeout_s=max(1.0, timeout_s),
        kiro_dir=kiro_dir_override,
        state_dir=state_dir_override,
    )


def _atomic_write_bytes(path: Path, data: bytes, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            try:
                tmp_path.chmod(mode)
            except OSError:
                pass
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _atomic_write_text(path: Path, text: str, mode: int | None = None) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"), mode=mode)


class StateStore:
    """Atomic per-session byte/turn cursor store (`~/.local/state/unpack/kiro-state.json`)."""

    def __init__(self, state_dir: Path | None = None) -> None:
        self.root = get_unpack_state_dir(state_dir)
        self.path = self.root / "kiro-state.json"

    def load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"version": 1, "sessions": {}}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("sessions"), dict):
                return data
        except (OSError, json.JSONDecodeError):
            return {"version": 1, "sessions": {}}
        return {"version": 1, "sessions": {}}

    def save(self, data: dict[str, Any]) -> None:
        _atomic_write_text(self.path, json.dumps(data, indent=2, sort_keys=True) + "\n", mode=0o600)

    def reset(self, repo_full_name: str | None = None) -> int:
        """Clear saved session cursors (all sessions, or only those matching `owner/name`)."""
        state = self.load()
        sessions = state.get("sessions")
        if not isinstance(sessions, dict) or not sessions:
            return 0
        if not repo_full_name:
            cleared = len(sessions)
            state["sessions"] = {}
            self.save(state)
            return cleared
        target = repo_full_name.strip().lower()
        remaining = {
            sid: entry
            for sid, entry in sessions.items()
            if not (isinstance(entry, dict) and str(entry.get("repo") or "").strip().lower() == target)
        }
        cleared = len(sessions) - len(remaining)
        if cleared:
            state["sessions"] = remaining
            self.save(state)
        return cleared


class SpoolStore:
    """Disk-backed offline queue (`~/.local/state/unpack/spool/`) for failed turn uploads."""

    def __init__(self, state_dir: Path | None = None) -> None:
        self.dir = get_unpack_state_dir(state_dir) / "spool"

    def enqueue(self, session_id: str, turn_index: int, payload: dict[str, Any]) -> Path:
        self.dir.mkdir(parents=True, exist_ok=True)
        stamp = int(time.time() * 1000)
        safe_sid = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in session_id)[:48]
        target = self.dir / f"{stamp:013d}_{safe_sid}_t{turn_index:04d}.json.gz"
        compressed = gzip.compress(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        _atomic_write_bytes(target, compressed, mode=0o600)
        return target

    def pending_files(self) -> list[Path]:
        if not self.dir.is_dir():
            return []
        return sorted(p for p in self.dir.glob("*.json.gz") if p.is_file())

    def clear(self) -> int:
        """Delete all pending spooled turn payloads and return count removed."""
        removed = 0
        for path in self.pending_files():
            try:
                path.unlink(missing_ok=True)
                removed += 1
            except OSError:
                pass
        return removed

    def drain(
        self,
        sender: Callable[[dict[str, Any]], dict[str, Any]],
        *,
        max_items: int = 50,
    ) -> tuple[int, int]:
        """Try to send pending spooled payloads in FIFO order. Returns `(sent, remaining)`."""
        files = self.pending_files()
        sent = 0
        for path in files[:max_items]:
            try:
                payload = json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))
            except (OSError, ValueError, gzip.BadGzipFile):
                path.unlink(missing_ok=True)
                continue
            try:
                sender(payload)
            except (IngestError, OSError, RuntimeError):
                break  # Server still unreachable; retry on next tick
            path.unlink(missing_ok=True)
            sent += 1
        return sent, len(self.pending_files())


class ProcessLock:
    """Non-blocking exclusive file lock (`watch.lock`) preventing concurrent watchers."""

    def __init__(self, state_dir: Path | None = None) -> None:
        self.path = get_unpack_state_dir(state_dir) / "watch.lock"
        self._fh: Any = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self.path.open("a+", encoding="utf-8")
        try:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._fh.close()
            self._fh = None
            return False
        self._fh.seek(0)
        self._fh.truncate()
        self._fh.write(f"{os.getpid()}\n")
        self._fh.flush()
        return True

    def release(self) -> None:
        if self._fh is not None:
            try:
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None


def _strip_for_metadata_mode(lines: list[str], sub_executions: dict[str, list[str]]) -> tuple[list[str], dict[str, list[str]]]:
    """Strip prompt/response/file text locally when a repo opts into `capture: metadata`."""
    def _clean(raw_lines: list[str]) -> list[str]:
        out: list[str] = []
        for ln in raw_lines:
            try:
                obj = json.loads(ln)
            except json.JSONDecodeError:
                continue
            payload = obj.get("payload") if isinstance(obj, dict) and isinstance(obj.get("payload"), dict) else obj
            if not isinstance(payload, dict):
                continue
            cleaned = dict(payload)
            for secret_key in ("content", "systemPrompt", "system_prompt", "output", "arguments", "input", "args"):
                if secret_key in cleaned:
                    cleaned[secret_key] = "[METADATA_ONLY]"
            wrapped = {"id": obj.get("id"), "timestamp": obj.get("timestamp"), "payload": cleaned}
            out.append(json.dumps(wrapped, ensure_ascii=False))
        return out

    return _clean(lines), {sid: _clean(slines) for sid, slines in sub_executions.items()}


def build_turn_ingest_payload(
    *,
    session: KiroSessionDir,
    repo_root: Path,
    repo_ref: dict[str, Any],
    turn_index: int,
    lines: list[str],
    sub_executions: dict[str, list[str]],
    capture_mode: str = "full",
    workspace_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble and locally scrub one Kiro V3 turn bundle for `POST /v1/ingest/turn`."""
    scanner = SecretScanner(repo_root)
    redactions: dict[str, int] = {}

    if capture_mode == "metadata":
        send_lines, send_subs = _strip_for_metadata_mode(lines, sub_executions)
        scrubbed_snapshot = None
    else:
        send_lines, redactions = scanner.redact_value(lines, redactions)
        send_subs, redactions = scanner.redact_value(sub_executions, redactions)
        scrubbed_snapshot: dict[str, Any] | None = None
        if workspace_snapshot is not None:
            scrubbed_snapshot, redactions = scanner.redact_value(workspace_snapshot, redactions)

    os_name = f"{platform.system().lower()}-{platform.release()}" if platform.system() else "unknown"
    return {
        "schema_version": 1,
        "agent": "kiro-v3",
        "capture_mode": capture_mode,
        "repo": repo_ref,
        "session": session.meta.as_dict(),
        "turn_index": turn_index,
        "lines": send_lines,
        "sub_executions": send_subs,
        "workspace_snapshot": scrubbed_snapshot,
        "redactions": redactions,
        "captured_at": datetime.now(UTC).isoformat(),
        "client": {
            "cli_version": __version__,
            "os": os_name,
            "collector": "kiro-watch",
        },
    }


def send_turn_payload(
    server_url: str,
    payload: dict[str, Any],
    *,
    token: str | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> dict[str, Any]:
    """Gzip-compress and POST a turn bundle to `{server_url}/v1/ingest/turn`."""
    if not token and not is_local_url(server_url):
        raise IngestError(
            f"No ingest token configured for non-local server {server_url}. "
            "Run `unpack kiro install --server ... --token ...` or set UNPACK_TOKEN."
        )

    endpoint = f"{server_url.rstrip('/')}/v1/ingest/turn"
    compressed = gzip.compress(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    headers = {
        "Content-Type": "application/json",
        "Content-Encoding": "gzip",
        "Accept": "application/json",
        "User-Agent": f"unpack-cli/{__version__}",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(endpoint, data=compressed, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            body = resp.read().decode("utf-8", errors="replace").strip()
            if not body:
                return {"status_code": resp.status}
            try:
                parsed = json.loads(body)
                return parsed if isinstance(parsed, dict) else {"status_code": resp.status, "body": parsed}
            except json.JSONDecodeError:
                return {"status_code": resp.status, "raw": body}
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace").strip()
        except OSError:
            err_body = ""
        detail = f": {err_body[:200]}" if err_body else ""
        raise IngestError(f"server returned HTTP {exc.code} for {endpoint}{detail}") from exc
    except urllib.error.URLError as exc:
        raise IngestError(f"could not reach {endpoint}: {exc.reason}") from exc
    except TimeoutError as exc:
        raise IngestError(f"request to {endpoint} timed out after {timeout_s:.1f}s") from exc


@dataclass
class SyncReport:
    sessions_scanned: int = 0
    sessions_skipped_internal: int = 0
    sessions_skipped_non_git: int = 0
    sessions_skipped_opt_out: int = 0
    turns_sent: int = 0
    turns_spooled: int = 0
    spool_drained: int = 0
    spool_remaining: int = 0
    legacy_v2_count: int = 0
    repos_synced: list[str] = field(default_factory=list)
    dry_run_payloads: list[dict[str, Any]] = field(default_factory=list)


def sync_once(
    cfg: KiroWatcherConfig,
    *,
    dry_run: bool = False,
    repo_filter: str | None = None,
    sender: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> SyncReport:
    """Scan `~/.kiro/sessions/`, extract newly finished turns, scrub locally, and deliver."""
    report = SyncReport()
    kiro_dir = get_kiro_home(cfg.kiro_dir)
    state_store = StateStore(cfg.state_dir)
    spool_store = SpoolStore(cfg.state_dir)
    state = state_store.load()
    sessions_state: dict[str, Any] = state.setdefault("sessions", {})
    normalized_filter = repo_filter.strip().lower() if repo_filter else None

    def _default_sender(payload: dict[str, Any]) -> dict[str, Any]:
        return send_turn_payload(
            cfg.server_url,
            payload,
            token=cfg.token,
            timeout_s=cfg.timeout_s,
        )

    tx = sender or _default_sender

    # Drain any previously spooled payloads first (FIFO order).
    if not dry_run:
        drained, remaining = spool_store.drain(tx)
        report.spool_drained = drained
        report.spool_remaining = remaining

    sessions, legacy_v2 = discover_v3_sessions(kiro_dir)
    report.legacy_v2_count = legacy_v2
    state_dirty = False
    repos_seen: list[str] = []

    for sess in sessions:
        report.sessions_scanned += 1
        ws_paths = sess.meta.workspace_paths
        if any(is_internal_eval_path(wp, cfg.state_dir) for wp in ws_paths):
            report.sessions_skipped_internal += 1
            continue

        repo_root, repo_ref = resolve_repo_for_workspace(ws_paths)
        if repo_root is None or repo_ref is None:
            report.sessions_skipped_non_git += 1
            continue

        repo_full = f"{repo_ref['owner']}/{repo_ref['name']}"
        if normalized_filter and repo_full.lower() != normalized_filter:
            continue

        yml_mode = read_unpack_yml_mode(repo_root)
        if yml_mode == "off":
            report.sessions_skipped_opt_out += 1
            continue
        capture_mode = yml_mode or "full"

        s_state = sessions_state.get(sess.session_id) or {}
        byte_offset = int(s_state.get("byte_offset", 0))
        next_turn_idx = int(s_state.get("next_turn_index", 1))
        snapshot_sent = bool(s_state.get("snapshot_sent", False))

        extracted = extract_new_turn_chunks(
            sess,
            byte_offset=byte_offset,
            next_turn_index=next_turn_idx,
        )
        if not extracted.turn_chunks:
            continue

        ws_snapshot = (
            capture_workspace_snapshot(repo_root, kiro_dir=kiro_dir)
            if not snapshot_sent
            else None
        )

        # Deliver each completed turn; cursor advances strictly after send OR safe spool write.
        sent_any = False
        for i, chunk in enumerate(extracted.turn_chunks):
            payload = build_turn_ingest_payload(
                session=sess,
                repo_root=repo_root,
                repo_ref=repo_ref,
                turn_index=chunk["turn_index"],
                lines=chunk["lines"],
                sub_executions=chunk["sub_executions"],
                capture_mode=capture_mode,
                workspace_snapshot=ws_snapshot if i == 0 else None,
            )
            if dry_run:
                report.dry_run_payloads.append(payload)
                report.turns_sent += 1
                sent_any = True
                continue

            try:
                tx(payload)
                report.turns_sent += 1
                sent_any = True
            except (IngestError, OSError, RuntimeError):
                spool_store.enqueue(sess.session_id, chunk["turn_index"], payload)
                report.turns_spooled += 1
                report.spool_remaining = len(spool_store.pending_files())

        if sent_any and repo_full not in repos_seen:
            repos_seen.append(repo_full)

        if not dry_run:
            sessions_state[sess.session_id] = {
                "byte_offset": extracted.new_byte_offset,
                "next_turn_index": extracted.next_turn_index,
                "snapshot_sent": True,
                "repo": repo_full,
                "updated_at": datetime.now(UTC).isoformat(),
            }
            state_dirty = True

    if state_dirty and not dry_run:
        state_store.save(state)

    report.repos_synced = repos_seen
    return report


def watch_loop(
    cfg: KiroWatcherConfig,
    *,
    dry_run: bool = False,
    max_ticks: int | None = None,
    on_tick: Callable[[SyncReport], None] | None = None,
) -> int:
    """Run `sync_once` on a fixed poll interval under an exclusive lockfile."""
    lock = ProcessLock(cfg.state_dir)
    if not lock.acquire():
        print("Unpack Kiro watcher is already running (lock held).", file=sys.stderr)
        return 1

    stop = False

    def _handle_stop(_signum: int, _frame: Any) -> None:
        nonlocal stop
        stop = True

    prev_int = signal.signal(signal.SIGINT, _handle_stop)
    prev_term = signal.signal(signal.SIGTERM, _handle_stop)
    ticks = 0
    try:
        while not stop:
            report = sync_once(cfg, dry_run=dry_run)
            if on_tick is not None:
                on_tick(report)
            ticks += 1
            if max_ticks is not None and ticks >= max_ticks:
                break
            slept = 0.0
            while not stop and slept < cfg.poll_seconds:
                step = min(0.25, cfg.poll_seconds - slept)
                time.sleep(step)
                slept += step
    finally:
        signal.signal(signal.SIGINT, prev_int)
        signal.signal(signal.SIGTERM, prev_term)
        lock.release()
    return 0


def inspect_session_dir(
    session_dir: Path,
    *,
    kiro_dir: Path | None = None,
) -> dict[str, Any]:
    """Parse and inspect a single Kiro V3 session directory with Tier 0 signals."""
    session_json = session_dir / "session.json"
    messages_jsonl = session_dir / "messages.jsonl"
    meta = json.loads(session_json.read_text(encoding="utf-8")) if session_json.is_file() else {}
    lines = messages_jsonl.read_text(encoding="utf-8", errors="replace").splitlines()
    sub_dir = session_dir / "sub-executions"
    subs = (
        {p.stem: p.read_text(encoding="utf-8", errors="replace").splitlines() for p in sub_dir.glob("*.jsonl")}
        if sub_dir.is_dir()
        else {}
    )
    parsed = parse_kiro_session(session_meta=meta, lines=lines, sub_executions=subs)
    repo_root, repo_ref = resolve_repo_for_workspace(parsed.meta.workspace_paths)
    snapshot = capture_workspace_snapshot(repo_root, kiro_dir=kiro_dir) if repo_root else None
    avail_skills = [s["name"] for s in (snapshot or {}).get("skills", [])]
    turns_out = []
    for turn in parsed.turns:
        turns_out.append({
            "turn": turn.as_dict(),
            "tier0": extract_tier0_signals(turn, available_skills=avail_skills),
        })
    return {
        "session_dir": str(session_dir),
        "repo": repo_ref,
        "meta": parsed.meta.as_dict(),
        "malformed_lines": parsed.malformed_lines,
        "duplicate_records_skipped": parsed.duplicate_records_skipped,
        "unknown_record_types": parsed.unknown_record_types,
        "workspace_snapshot_counts": {
            "steering": len((snapshot or {}).get("steering", [])),
            "skills": len(avail_skills),
            "mcp_servers": len((snapshot or {}).get("mcp_servers", [])),
            "specs": len((snapshot or {}).get("specs", [])),
        },
        "turns": turns_out,
    }
