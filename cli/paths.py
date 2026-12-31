"""Where Unpack keeps things on this machine."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

DEFAULT_SERVER = "http://localhost:8000"


def state_dir() -> Path:
    return Path(os.environ.get("UNPACK_STATE_DIR") or Path.home() / ".local" / "state" / "unpack").expanduser()


def config_path() -> Path:
    return Path(os.environ.get("UNPACK_CONFIG_PATH") or Path.home() / ".config" / "unpack" / "config.json").expanduser()


def write_private(path: Path, text: str) -> None:
    """Replace a file in one step, readable only by its owner."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)  # mkstemp makes it 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def load_config() -> dict[str, Any]:
    """User settings. A damaged file counts as empty."""
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_config(**changes: Any) -> dict[str, Any]:
    data = {**load_config(), **changes}
    write_private(config_path(), json.dumps({k: v for k, v in data.items() if v is not None}, indent=2, sort_keys=True) + "\n")
    return data


def server_url() -> str:
    return str(os.environ.get("UNPACK_SERVER") or load_config().get("server") or DEFAULT_SERVER).rstrip("/")


def is_internal_eval_path(workspace_path: str | Path) -> bool:
    """Anti-recursion guard: True when a session belongs to Unpack's own headless evaluator."""
    root = Path(os.path.realpath(str(state_dir())))
    try:
        candidate = Path(os.path.realpath(str(Path(workspace_path).expanduser())))
    except OSError:
        return False
    return candidate == root or root in candidate.parents
