"""Runs Unpack's programs in the background: launchd on macOS, systemd on Linux. No administrator rights needed."""

from __future__ import annotations

import os
import platform
import shlex
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

from . import paths

OLD = {"Darwin": Path("Library/LaunchAgents/dev.unpack.kiro-watch.plist"), "Linux": Path(".config/systemd/user/unpack-kiro-watch.service")}


@dataclass(frozen=True)
class Job:
    """One background program."""

    label: str
    unit: str
    about: str
    args: tuple[str, ...] = ()  # none: `unpack run`
    folder: str = ""
    log: str = "/dev/null"


AGENT = Job("dev.unpack.agent", "unpack.service", "checks AI coding sessions on this machine")


def service_path(job: Job = AGENT) -> Path | None:
    return {
        "Darwin": Path.home() / "Library" / "LaunchAgents" / f"{job.label}.plist",
        "Linux": Path.home() / ".config" / "systemd" / "user" / job.unit,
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


def plist(job: Job = AGENT) -> str:
    args = "".join(f"<string>{escape(a)}</string>" for a in job.args or command())
    env = "".join(f"<key>{escape(k)}</key><string>{escape(v)}</string>" for k, v in _environment().items())
    folder = f"\n  <key>WorkingDirectory</key><string>{escape(job.folder)}</string>" if job.folder else ""
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{job.label}</string>{folder}
  <key>ProgramArguments</key><array>{args}</array>
  <key>EnvironmentVariables</key><dict>{env}</dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>{escape(job.log)}</string>
  <key>StandardErrorPath</key><string>{escape(job.log)}</string>
</dict></plist>
"""


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


def unit(job: Job = AGENT) -> str:
    env = "\n".join(f"Environment={_quote(f'{k}={v}')}" for k, v in _environment().items())
    folder = f"\nWorkingDirectory={job.folder.replace('%', '%%')}" if job.folder else ""
    out = "null" if job.log == "/dev/null" else f"append:{job.log.replace('%', '%%')}"
    return f"""[Unit]
Description=Unpack: {job.about}

[Service]
{env}{folder}
ExecStart={" ".join(_quote(a) for a in job.args or command())}
Restart=always
RestartSec=30
Nice=10
CPUWeight=20
StandardOutput={out}
StandardError={out}

[Install]
WantedBy=default.target
"""


def _run(*cmd: str) -> tuple[bool, str]:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    return res.returncode == 0, res.stderr.strip()


def install(job: Job = AGENT) -> tuple[bool, str]:
    """Write and start the service. Returns (running, note)."""
    _remove_old()
    path = service_path(job)
    if path is None:
        return False, "No background service on this system. Keep `unpack run` running yourself."
    path.parent.mkdir(parents=True, exist_ok=True)
    if platform.system() == "Darwin":
        path.write_text(plist(job), encoding="utf-8")
        domain = f"gui/{os.getuid()}"
        _run("launchctl", "bootout", f"{domain}/{job.label}")
        for wait in (0, 1, 2, 4):  # macOS needs a moment to end the old one
            time.sleep(wait)
            ok, note = _run("launchctl", "bootstrap", domain, str(path))
            if ok:
                break
    else:
        path.write_text(unit(job), encoding="utf-8")
        _run("systemctl", "--user", "daemon-reload")
        ok, note = _run("systemctl", "--user", "enable", "--now", job.unit)
        if ok:
            ok, note = _run("systemctl", "--user", "restart", job.unit)
    if ok:
        return True, ""
    return False, f"The background service could not start ({note[:200] or 'no reason given'}). Run `unpack run` to start it by hand."


def running(job: Job = AGENT) -> bool:
    if platform.system() == "Darwin":
        return _run("launchctl", "print", f"gui/{os.getuid()}/{job.label}")[0]
    return platform.system() == "Linux" and _run("systemctl", "--user", "is-active", "--quiet", job.unit)[0]


def remove(job: Job = AGENT) -> bool:
    _remove_old()
    path = service_path(job)
    if path is None or not path.exists():
        return False
    if platform.system() == "Darwin":
        _run("launchctl", "bootout", f"gui/{os.getuid()}/{job.label}")
        path.unlink()
    else:
        _run("systemctl", "--user", "disable", "--now", job.unit)
        path.unlink(missing_ok=True)
        _run("systemctl", "--user", "daemon-reload")
    return True


# Without a service manager, as in a container or in WSL without systemd


def _group_file() -> Path:
    return paths.state_dir() / "background.pid"


def start_without_manager() -> None:
    """Run in the background until the computer restarts. The loop starts `unpack run` again after an update, as a service manager would."""
    loop = f"while :; do {shlex.join(command())}; sleep 30; done"
    paths.state_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
    proc = subprocess.Popen(["sh", "-c", loop], env={**os.environ, **_environment()}, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)
    _group_file().write_text(str(proc.pid))


def stop_without_manager() -> bool:
    """Stop what start_without_manager started. False if there is nothing."""
    try:
        group = int(_group_file().read_text())
        cmd = Path(f"/proc/{group}/cmdline")
        ours = not cmd.exists() or shlex.join(command()).encode() in cmd.read_bytes()  # the number may belong to another program by now
        _group_file().unlink()
        if not ours:
            return False
        os.killpg(group, signal.SIGTERM)
    except (OSError, ValueError):
        return False
    try:
        for _ in range(100):  # a round that is under way ends first
            time.sleep(0.1)
            os.killpg(group, 0)
        os.killpg(group, signal.SIGKILL)
    except OSError:
        pass  # all of it has ended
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
