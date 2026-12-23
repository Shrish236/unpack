"""Runs `unpack run` in the background: launchd on macOS, systemd on Linux. No administrator rights needed."""

from __future__ import annotations

import os
import platform
import subprocess
import sys
import time
from pathlib import Path
from xml.sax.saxutils import escape

LABEL = "dev.unpack.agent"
UNIT = "unpack.service"
OLD = {"Darwin": Path("Library/LaunchAgents/dev.unpack.kiro-watch.plist"), "Linux": Path(".config/systemd/user/unpack-kiro-watch.service")}


def service_path() -> Path | None:
    return {
        "Darwin": Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist",
        "Linux": Path.home() / ".config" / "systemd" / "user" / UNIT,
    }.get(platform.system())


def command() -> list[str]:
    """The stable `unpack` link if there is one, so that updates keep working. Otherwise this Python."""
    from .updater import link_path

    link = link_path()
    return [str(link), "run"] if link.exists() else [sys.executable, "-m", "cli", "run"]


def _environment() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k in ("UNPACK_STATE_DIR", "UNPACK_CONFIG_PATH", "UNPACK_KIRO_DIR", "UNPACK_KIRO_BIN")}
    # Services start with a short PATH, and git and kiro-cli may live elsewhere.
    env["PATH"] = os.environ.get("PATH", "/usr/bin:/bin")
    if command()[1] == "-m":
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
    return env


def plist() -> str:
    args = "".join(f"<string>{escape(a)}</string>" for a in command())
    env = "".join(f"<key>{escape(k)}</key><string>{escape(v)}</string>" for k, v in _environment().items())
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key><array>{args}</array>
  <key>EnvironmentVariables</key><dict>{env}</dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>/dev/null</string>
  <key>StandardErrorPath</key><string>/dev/null</string>
</dict></plist>
"""


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


def unit() -> str:
    env = "\n".join(f"Environment={_quote(f'{k}={v}')}" for k, v in _environment().items())
    return f"""[Unit]
Description=Unpack: checks AI coding sessions on this machine

[Service]
{env}
ExecStart={" ".join(_quote(a) for a in command())}
Restart=always
RestartSec=30
Nice=10
CPUWeight=20
StandardOutput=null
StandardError=null

[Install]
WantedBy=default.target
"""


def _run(*cmd: str) -> tuple[bool, str]:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    return res.returncode == 0, res.stderr.strip()


def install() -> tuple[bool, str]:
    """Write and start the service. Returns (running, note)."""
    _remove_old()
    path = service_path()
    if path is None:
        return False, "No background service on this system. Keep `unpack run` running yourself."
    path.parent.mkdir(parents=True, exist_ok=True)
    if platform.system() == "Darwin":
        path.write_text(plist(), encoding="utf-8")
        domain = f"gui/{os.getuid()}"
        _run("launchctl", "bootout", f"{domain}/{LABEL}")
        for wait in (0, 1, 2, 4):  # macOS needs a moment to end the old one
            time.sleep(wait)
            ok, note = _run("launchctl", "bootstrap", domain, str(path))
            if ok:
                break
    else:
        path.write_text(unit(), encoding="utf-8")
        _run("systemctl", "--user", "daemon-reload")
        ok, note = _run("systemctl", "--user", "enable", "--now", UNIT)
        if ok:
            ok, note = _run("systemctl", "--user", "restart", UNIT)
    if ok:
        return True, ""
    return False, f"The background service could not start ({note[:200] or 'no reason given'}). Run `unpack run` to start it by hand."


def running() -> bool:
    if platform.system() == "Darwin":
        return _run("launchctl", "print", f"gui/{os.getuid()}/{LABEL}")[0]
    return platform.system() == "Linux" and _run("systemctl", "--user", "is-active", "--quiet", UNIT)[0]


def remove() -> bool:
    _remove_old()
    path = service_path()
    if path is None or not path.exists():
        return False
    if platform.system() == "Darwin":
        _run("launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}")
        path.unlink()
    else:
        _run("systemctl", "--user", "disable", "--now", UNIT)
        path.unlink(missing_ok=True)
        _run("systemctl", "--user", "daemon-reload")
    return True


def _remove_old() -> None:
    """Stop the watcher that versions before 0.2 installed."""
    rel = OLD.get(platform.system())
    path = Path.home() / rel if rel else None
    if path is None or not path.exists():
        return
    if platform.system() == "Darwin":
        _run("launchctl", "bootout", f"gui/{os.getuid()}", str(path))
    else:
        _run("systemctl", "--user", "disable", "--now", path.name)
    path.unlink(missing_ok=True)
