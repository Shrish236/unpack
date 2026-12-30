"""Updates Unpack in place. Each version has its own folder, and one link says which is in use.

A release counts only if it was signed with the release key, whose private half never touches the
server. After an update the new version has to prove itself; if it can't, the old one comes back.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import __version__, api
from .store import Store

log = logging.getLogger("unpack.update")
RELEASE_KEY = "8TvuAupwovc5o7jue1fg8T2OhgSgwaoIxXSEizbFrvU="  # base64 of the Ed25519 public key; updates are off while it is empty
MAX_WHEEL = 50_000_000
MAX_STARTS = 3


def home() -> Path:
    return Path(os.environ.get("UNPACK_HOME") or Path.home() / ".local" / "share" / "unpack").expanduser()


def link_path() -> Path:
    return home() / "current" / "bin" / "unpack"


def _numbers(v: str) -> tuple[int, ...]:
    if not re.fullmatch(r"\d+(\.\d+){1,3}", v):
        raise ValueError(f"{v!r} is not a version")
    return tuple(int(x) for x in v.split("."))


def signed_text(version: str, sha256: str) -> bytes:
    return f"unpack-cli {version} {sha256}".encode()


def signature_ok(release: dict[str, Any], key: str | None = None) -> bool:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        public = Ed25519PublicKey.from_public_bytes(base64.b64decode(key or RELEASE_KEY))
        public.verify(base64.b64decode(release["signature"]), signed_text(release["version"], release["sha256"]))
        return True
    except (InvalidSignature, ValueError, KeyError, TypeError):
        return False


def wanted(release: dict[str, Any] | None, store: Store) -> bool:
    """Newer, not stopped, not known bad, and this machine's turn in the rollout."""
    if not release or release.get("stopped") or not RELEASE_KEY or not link_path().exists():
        return False
    version = str(release["version"])
    if _numbers(version) <= _numbers(__version__) or store.note("bad_version") == version:
        return False
    device = store.note("device_seed")
    if not device:
        device = os.urandom(8).hex()
        store.set_note("device_seed", device)
    slot = int(hashlib.sha256(f"{device}{version}".encode()).hexdigest(), 16) % 100
    return slot < int(release.get("rollout_pct", 100))


def _switch(version_dir: Path) -> None:
    """Point `current` at a version in one step."""
    tmp = home() / f".current-{os.getpid()}"
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(version_dir)
    os.replace(tmp, home() / "current")


def _make_env(target: Path, wheel: Path) -> None:
    uv = shutil.which("uv") or (str(home() / "bin" / "uv") if (home() / "bin" / "uv").exists() else None)
    if uv:
        steps = [[uv, "venv", "--quiet", "--python", ">=3.12", str(target)],
                 [uv, "pip", "install", "--quiet", "--python", str(target / "bin" / "python"), str(wheel)]]
    else:
        steps = [[sys.executable, "-m", "venv", str(target)], [str(target / "bin" / "python"), "-m", "pip", "install", "--quiet", str(wheel)]]
    for step in steps:
        subprocess.run(step, check=True, capture_output=True, timeout=600)


def update(server: str, release: dict[str, Any], store: Store) -> bool:
    """Install the release and switch to it. True when the caller should restart."""
    if not signature_ok(release):
        log.error("release %s has no valid signature and was not installed", release.get("version"))
        return False
    version = str(release["version"])
    _numbers(version)
    url = urllib.parse.urljoin(server + "/", str(release["url"]))
    api.check_url(url)
    target = home() / "versions" / version
    with tempfile.TemporaryDirectory() as tmp:
        wheel = Path(tmp) / f"unpack_cli-{version}-py3-none-any.whl"
        with urllib.request.urlopen(url, timeout=120) as resp:
            data = resp.read(MAX_WHEEL + 1)
        if hashlib.sha256(data).hexdigest() != release["sha256"]:
            log.error("release %s does not match its checksum and was not installed", version)
            return False
        wheel.write_bytes(data)
        try:
            shutil.rmtree(target, ignore_errors=True)
            _make_env(target, wheel)
            out = subprocess.run([str(target / "bin" / "unpack"), "--version"], capture_output=True, text=True, timeout=60, check=True).stdout
            if version not in out:
                raise ValueError("the new version does not report its own number")
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            log.error("release %s could not be installed: %s", version, type(exc).__name__)
            shutil.rmtree(target, ignore_errors=True)
            store.set_note("bad_version", version)
            return False
    previous = os.path.realpath(home() / "current")
    store.set_note("on_trial", json.dumps({"version": version, "previous": previous, "starts": 0}))
    _switch(target)
    return True


def started(store: Store) -> bool:
    """Call at start-up. True when a new version kept failing and the old one was put back."""
    raw = store.note("on_trial")
    if not raw:
        return False
    trial = json.loads(raw)
    trial["starts"] += 1
    if trial["starts"] > MAX_STARTS and Path(trial["previous"]).is_dir():
        log.error("version %s kept failing; going back", trial["version"])
        store.set_note("bad_version", trial["version"])
        store.set_note("on_trial", "")
        _switch(Path(trial["previous"]))
        return True
    store.set_note("on_trial", json.dumps(trial))
    return False


def healthy(store: Store) -> None:
    """Call after the first full round of work. Ends the trial and removes versions no longer needed."""
    raw = store.note("on_trial")
    if not raw:
        return
    keep = {os.path.realpath(home() / "current"), os.path.realpath(json.loads(raw)["previous"])}
    store.set_note("on_trial", "")
    for old in (home() / "versions").iterdir():
        if os.path.realpath(old) not in keep:
            shutil.rmtree(old, ignore_errors=True)
