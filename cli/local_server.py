"""The Unpack server on this computer, set up by `./install.sh --server local`.

Everything it needs is in one folder, apart from the database, which is a Docker container with its own volume.
"""

from __future__ import annotations

import argparse
import base64
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from . import service, updater

DB = "unpack-local-db"  # the container and its volume
IMAGE = "postgres:16-alpine"


def home() -> Path:
    return updater.home() / "server"


def exists() -> bool:
    return (home() / ".env").exists()


def settings() -> dict[str, str]:
    """What stands in the server's .env file."""
    try:
        lines = (home() / ".env").read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    return dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))


def url() -> str:
    return settings().get("UNPACK_BASE_URL", "")


def jobs() -> tuple[service.Job, service.Job]:
    python, app, logs = str(home() / "venv/bin/python"), str(home() / "app"), home() / "logs"
    port = url().rsplit(":", 1)[-1]
    return (
        service.Job("dev.unpack.server", "unpack-server.service", "the server on this computer", (
            python, "-m", "uvicorn", "server.app.main:app", "--host", "127.0.0.1", "--port", port, "--log-level", "warning"), app, str(logs / "server.log")),
        service.Job("dev.unpack.worker", "unpack-worker.service", "finds repeated problems and writes fixes", (
            python, "-m", "server.app.jobs.worker"), app, str(logs / "worker.log")),
    )


# the database


def _docker(*args: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(args, 1, "", str(exc))


def docker_ready() -> bool:
    return _docker("info").returncode == 0


def _free_port(first: int) -> int:
    for port in range(first, first + 50):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise SystemExit("Unpack: no free port was found for the database.")


def configure(port: int) -> None:
    """Write the settings once. The secrets are kept on updates, because without them nobody can read the stored sessions."""
    if exists():
        if url() != f"http://localhost:{port}":
            text = (home() / ".env").read_text(encoding="utf-8")
            (home() / ".env").write_text(text.replace(f"UNPACK_BASE_URL={url()}", f"UNPACK_BASE_URL=http://localhost:{port}"), encoding="utf-8")
        return
    if _docker("volume", "inspect", DB).returncode == 0:
        raise SystemExit("Unpack: the database of an earlier installation is still there, but its keys are gone, so nobody can read it.\n"
                         "Remove it with ./uninstall.sh, then install again.")
    home().mkdir(parents=True, exist_ok=True, mode=0o700)
    path = home() / ".env"
    path.touch(mode=0o600)
    path.write_text(f"""# Settings of the Unpack server on this computer. After a change: unpack server restart
# What each value does, and what else can be set: https://github.com/unpack-labs/unpack/blob/main/docs/configuration.md
UNPACK_BASE_URL=http://localhost:{port}
DATABASE_URL=postgresql://unpack:{secrets.token_hex(16)}@localhost:{_free_port(54320)}/unpack
DATA_DIR={home() / "data"}
SESSION_SECRET={secrets.token_hex(32)}
TOKEN_ENCRYPTION_KEY={base64.urlsafe_b64encode(os.urandom(32)).decode()}
DEV_VIEWER_LOGIN=local

# Kiro credits a day for all AI work together. `unpack ai 200` changes it too.
DAILY_CREDITS=100
# AI models: one reviews sessions, one finds patterns and writes the fixes. Empty: the default model of your harness.
# `unpack model` shows the names, and changes both for one machine.
ANALYSIS_MODEL=
SUGGESTION_MODEL=
# Sessions needed for a problem to count as repeated, and to judge whether a fix worked.
ISSUE_MIN_SESSIONS=3
# Who writes the fixes: auto (Kiro, then Claude Code), kiro, claude or off
LOCAL_AI=auto
""", encoding="utf-8")


def start_database() -> None:
    if _docker("container", "inspect", DB).returncode == 0:
        done = _docker("start", DB)
    else:
        login, port = settings()["DATABASE_URL"].removeprefix("postgresql://unpack:").removesuffix("/unpack").split("@localhost:")
        done = _docker("run", "-d", "--name", DB, "--restart", "unless-stopped", "-p", f"127.0.0.1:{port}:5432", "-v", f"{DB}:/var/lib/postgresql/data",
                       "-e", "POSTGRES_USER=unpack", "-e", "POSTGRES_DB=unpack", "-e", f"POSTGRES_PASSWORD={login}", IMAGE, timeout=600)
    if done.returncode:
        raise SystemExit(f"Unpack: the database could not start: {done.stderr.strip()[-300:]}")
    for _ in range(60):
        # The server inside listens on the network only once its first set-up is over.
        if _docker("exec", DB, "pg_isready", "-q", "-h", "127.0.0.1", "-U", "unpack", "-d", "unpack").returncode == 0:
            return
        time.sleep(1)
    raise SystemExit("Unpack: the database did not get ready within a minute.")


def migrate() -> None:
    # A clean environment: a DATABASE_URL of another project must not win over the .env file.
    env = {k: v for k, v in os.environ.items() if k in ("HOME", "PATH", "LANG")}
    res = subprocess.run([str(home() / "venv/bin/python"), "-m", "alembic", "-c", "server/alembic.ini", "upgrade", "head"], cwd=home() / "app",
                         env=env, capture_output=True, text=True, timeout=300, check=False)
    if res.returncode:
        raise SystemExit(f"Unpack: the database could not be set up: {res.stderr.strip()[-600:]}")


# the server and the worker


def _pid_file(job: service.Job) -> Path:
    return home() / f"{job.label}.pid"


def _alive(job: service.Job) -> int | None:
    """The process we started ourselves, on systems without a service manager."""
    try:
        pid = int(_pid_file(job).read_text())
        os.kill(pid, 0)
        cmd = Path(f"/proc/{pid}/cmdline")
        if cmd.exists() and str(home()).encode() not in cmd.read_bytes():
            return None  # the number now belongs to another program
        return pid
    except (OSError, ValueError):
        return None


def running() -> bool:
    return all(service.running(j) or _alive(j) for j in jobs())


def answers(timeout: float = 2) -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url() + "/readyz", timeout=timeout) as resp:
            return resp.status == 200
    except (OSError, ValueError):
        return False


def start() -> None:
    (home() / "logs").mkdir(exist_ok=True)
    start_database()
    for job in jobs():
        ok, _ = service.install(job)
        if not ok and not _alive(job):
            service.remove(job)
            env = {k: v for k, v in os.environ.items() if k in ("HOME", "PATH", "LANG") or k.startswith("UNPACK_")}
            with Path(job.log).open("ab") as out:
                proc = subprocess.Popen(job.args, cwd=job.folder, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True)
            _pid_file(job).write_text(str(proc.pid))
    for _ in range(60):
        if answers():
            return
        time.sleep(1)
    raise SystemExit(f"Unpack: the server did not start. See {home() / 'logs/server.log'}")


def stop(database: bool = False) -> None:
    for job in jobs():
        service.remove(job)
        if pid := _alive(job):
            os.kill(pid, signal.SIGTERM)
            for _ in range(50):
                if not _alive(job):
                    break
                try:
                    os.waitpid(pid, os.WNOHANG)
                except ChildProcessError:
                    pass
                time.sleep(0.1)
            else:
                os.kill(pid, signal.SIGKILL)
        _pid_file(job).unlink(missing_ok=True)
    if database:
        _docker("stop", DB)


def remove(keep_data: bool = False) -> None:
    """The programs, the database and everything in it. `keep_data` leaves the database and its keys for a later installation."""
    stop()
    _docker("rm", "-f", DB)
    if keep_data:
        for part in ("app", "venv", "logs"):
            shutil.rmtree(home() / part, ignore_errors=True)
        return
    _docker("volume", "rm", "-f", DB)
    shutil.rmtree(home(), ignore_errors=True)


def command(what: str) -> int:
    if not exists():
        print("There is no Unpack server on this computer. `./install.sh --server local` in the Unpack folder sets one up.", file=sys.stderr)
        return 1
    if what in ("stop", "restart"):
        stop(database=what == "stop")
    if what in ("start", "restart"):
        if not docker_ready():
            print("Start Docker first; the database runs in it.", file=sys.stderr)
            return 1
        start()
    print(f"The server is {'running at ' + url() if answers() else 'not running'}. Settings: {home() / '.env'}. Logs: {home() / 'logs'}")
    return 0


def main() -> None:
    """For install.sh."""
    p = argparse.ArgumentParser(prog="python -m cli.local_server")
    p.add_argument("step", choices=("configure", "stop", "start"))
    p.add_argument("--port", type=int, default=8000)
    args = p.parse_args()
    if args.step == "configure":
        configure(args.port)
    elif args.step == "stop":
        stop()
    else:
        start_database()
        migrate()
        start()


if __name__ == "__main__":
    main()
