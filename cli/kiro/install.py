"""One-time OS user-service installer for `unpack kiro watch` (launchd on macOS, systemd on Linux)."""

from __future__ import annotations

import platform
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

from .sessions import get_unpack_state_dir
from .watcher import DEFAULT_POLL_SECONDS, get_kiro_config_path, save_kiro_config

LAUNCHD_LABEL = "dev.unpack.kiro-watch"
SYSTEMD_UNIT = "unpack-kiro-watch.service"


def _launchd_plist_path(home: Path | None = None) -> Path:
    base = home or Path.home()
    return base / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"


def _systemd_unit_path(home: Path | None = None) -> Path:
    base = home or Path.home()
    return base / ".config" / "systemd" / "user" / SYSTEMD_UNIT


def render_launchd_plist(*, python_executable: str, pkg_parent: str, log_dir: Path) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>{LAUNCHD_LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>{python_executable}</string>
    <string>-m</string>
    <string>cli</string>
    <string>kiro</string>
    <string>watch</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PYTHONPATH</key>
    <string>{pkg_parent}</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>{log_dir / "watch.stdout.log"}</string>
  <key>StandardErrorPath</key>
  <string>{log_dir / "watch.stderr.log"}</string>
</dict>
</plist>
"""


def render_systemd_unit(*, python_executable: str, pkg_parent: str) -> str:
    py = shlex.quote(python_executable)
    pp = shlex.quote(pkg_parent)
    return f"""[Unit]
Description=Unpack read-only Kiro session watcher
After=network-online.target

[Service]
Type=simple
Environment=PYTHONPATH={pp}
ExecStart={py} -m cli kiro watch
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
"""


def install_watcher_service(
    *,
    server_url: str,
    token: str | None = None,
    poll_seconds: float = DEFAULT_POLL_SECONDS,
    python_executable: str | None = None,
    system_override: str | None = None,
    home_override: Path | None = None,
    config_path: Path | None = None,
    state_dir: Path | None = None,
    start_service: bool = True,
) -> dict[str, Any]:
    """Save watcher config and install the OS user service so it survives sleep and reboots."""
    cfg_path = save_kiro_config(
        server_url=server_url,
        token=token,
        poll_seconds=poll_seconds,
        config_path=config_path,
    )
    py_bin = python_executable or sys.executable
    pkg_parent = str(Path(__file__).resolve().parents[2])
    system = (system_override or platform.system()).lower()
    log_dir = get_unpack_state_dir(state_dir) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)

    service_path: Path | None = None
    started = False
    note = ""

    if system == "darwin":
        service_path = _launchd_plist_path(home_override)
        service_path.parent.mkdir(parents=True, exist_ok=True)
        service_path.write_text(
            render_launchd_plist(python_executable=py_bin, pkg_parent=pkg_parent, log_dir=log_dir),
            encoding="utf-8",
        )
        if start_service:
            subprocess.run(["launchctl", "unload", str(service_path)], capture_output=True, check=False)
            res = subprocess.run(["launchctl", "load", "-w", str(service_path)], capture_output=True, check=False)
            started = res.returncode == 0
            if not started:
                note = res.stderr.decode("utf-8", errors="replace").strip()
    elif system == "linux":
        service_path = _systemd_unit_path(home_override)
        service_path.parent.mkdir(parents=True, exist_ok=True)
        service_path.write_text(
            render_systemd_unit(python_executable=py_bin, pkg_parent=pkg_parent),
            encoding="utf-8",
        )
        if start_service:
            subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, check=False)
            res = subprocess.run(
                ["systemctl", "--user", "enable", "--now", SYSTEMD_UNIT],
                capture_output=True,
                check=False,
            )
            started = res.returncode == 0
            if not started:
                note = "systemd --user unavailable; run `unpack kiro watch` directly or in your setup script"
    else:
        note = f"Unsupported OS service manager ({system}); run `unpack kiro watch` in the background."

    return {
        "config_path": cfg_path,
        "service_path": service_path,
        "started": started,
        "note": note,
    }


def uninstall_watcher_service(
    *,
    remove_config: bool = False,
    system_override: str | None = None,
    home_override: Path | None = None,
    config_path: Path | None = None,
    stop_service: bool = True,
) -> dict[str, bool]:
    """Remove the OS user service and optionally remove `~/.config/unpack/kiro.json`."""
    system = (system_override or platform.system()).lower()
    removed_service = False

    if system == "darwin":
        path = _launchd_plist_path(home_override)
        if path.exists():
            if stop_service:
                subprocess.run(["launchctl", "unload", str(path)], capture_output=True, check=False)
            path.unlink()
            removed_service = True
    elif system == "linux":
        path = _systemd_unit_path(home_override)
        if path.exists():
            if stop_service:
                subprocess.run(
                    ["systemctl", "--user", "disable", "--now", SYSTEMD_UNIT],
                    capture_output=True,
                    check=False,
                )
            path.unlink()
            removed_service = True

    removed_config = False
    if remove_config:
        cfg = get_kiro_config_path(config_path)
        if cfg.exists():
            cfg.unlink()
            removed_config = True

    return {"removed_service": removed_service, "removed_config": removed_config}
