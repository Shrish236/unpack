"""Finds Kiro session logs on this machine and the repository each one belongs to."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from cli.git_info import GitError, get_repo_ref, get_repo_root
from cli.paths import state_dir

_UNPACK_YML_CAPTURE_RE = re.compile(r"^\s*capture\s*:\s*(off|metadata|full)\s*$", re.IGNORECASE)


def get_kiro_home(override: Path | None = None) -> Path:
    """Return the Kiro root directory (~/.kiro). Kiro V3 stores sessions under ~/.kiro/sessions."""
    if override is not None:
        return override.expanduser()
    env = os.environ.get("UNPACK_KIRO_DIR")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".kiro"


def is_internal_eval_path(workspace_path: str | Path) -> bool:
    """Anti-recursion guard: True when a Kiro session belongs to Unpack's own headless evaluator."""
    root = Path(os.path.realpath(str(state_dir())))
    try:
        candidate = Path(os.path.realpath(str(Path(workspace_path).expanduser())))
    except OSError:
        return False
    return candidate == root or root in candidate.parents


def session_logs(kiro_dir: Path | None = None) -> list[tuple[Path, int, float]]:
    """Every session folder with its log's size and time. Reads no file contents, so it is cheap."""
    found = []
    try:
        workspaces = [e for e in os.scandir(get_kiro_home(kiro_dir) / "sessions") if e.is_dir() and e.name != "cli"]
    except OSError:
        return []
    for ws in workspaces:
        try:
            entries = [e for e in os.scandir(ws.path) if e.name.startswith("sess_") and e.is_dir()]
        except OSError:
            continue
        for e in entries:
            try:
                st = os.stat(os.path.join(e.path, "messages.jsonl"))
            except OSError:
                continue
            found.append((Path(e.path), st.st_size, st.st_mtime))
    return found


def read_session(folder: Path) -> tuple[dict[str, Any], list[str], dict[str, list[str]]] | None:
    """session.json, the complete log lines, and each subagent's log. None when it can't be read yet."""
    try:
        meta = json.loads((folder / "session.json").read_text(encoding="utf-8", errors="replace"))
        raw = (folder / "messages.jsonl").read_bytes()
    except (OSError, ValueError):
        return None
    if not isinstance(meta, dict):
        return None
    raw = raw[: raw.rfind(b"\n") + 1]  # the last line may still be being written
    lines = [x for x in raw.decode("utf-8", errors="replace").split("\n") if x.strip()]
    subs = {}
    for path in (folder / "sub-executions").glob("*.jsonl"):
        try:
            subs[path.stem] = [x for x in path.read_text(encoding="utf-8", errors="replace").split("\n") if x.strip()]
        except OSError:
            continue
    return meta, lines, subs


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
