"""The whole product as real programs: server, worker, database and the laptop program. Only Kiro and GitHub are made up."""

from __future__ import annotations

import os
import re
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import psycopg2
import pytest

from tests import replay

from .fake_github import FakeGitHub

ROOT = Path(__file__).resolve().parents[2]
WORKER = os.environ.get("PYTEST_XDIST_WORKER", "gw0")


def until(what: Callable[[], Any], seconds: float = 40, why: str | Callable[[], str] = "it did not happen in time") -> Any:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if found := what():
            return found
        time.sleep(0.2)
    raise AssertionError(why() if callable(why) else why)


def days_ago(n: float) -> str:
    """The repository page looks at recent weeks only, so a story with fixed dates would fail some day."""
    return (datetime.now(UTC) - timedelta(days=n)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def clean_env(**more: Any) -> dict[str, str]:
    """No setting of the person who runs the tests may leak in, least of all their real Kiro, sign-in or keys."""
    keep = {k: v for k, v in os.environ.items() if k in ("LANG", "LC_ALL", "TMPDIR", "LD_LIBRARY_PATH", "COVERAGE_PROCESS_START")}
    return keep | {"PYTHONPATH": str(ROOT), "PYTHONUNBUFFERED": "1", **{k: str(v) for k, v in more.items()}}


class Stack:
    """A server with its worker and database, and GitHub."""

    def __init__(self, tmp: Path, *, one_person: bool = True) -> None:
        self.tmp = tmp / "server"
        self.tmp.mkdir()
        self.hub = FakeGitHub()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.url = self.hub.home = f"http://localhost:{self.port}"
        self.programs: dict[str, subprocess.Popen[bytes]] = {}
        self.db = f"unpack_e2e_{WORKER}_{os.getpid()}"  # programs left behind by a run that was killed must not take the jobs of this one
        self._sql(f'DROP DATABASE IF EXISTS "{self.db}" WITH (FORCE)', f'CREATE DATABASE "{self.db}" OWNER unpack')
        self.kiro_log = tmp / "server-kiro.log"
        self.env = clean_env(
            PATH=fake_programs(tmp / "server-bin"), HOME=self.tmp, DATABASE_URL=f"postgresql://unpack:unpackpass@localhost:5432/{self.db}",
            UNPACK_BASE_URL=self.url, SESSION_SECRET="made-up-session-secret-that-is-long-enough", TOKEN_ENCRYPTION_KEY="Yx4bq7Pn1hjVQ1xq0mD3xV0aXlYl7vHk1m3Pz0cQe6U=",
            DATA_DIR=self.tmp / "data", CLI_DIR=self.tmp / "no-wheels", DEV_VIEWER_LOGIN="ana" if one_person else "", GITHUB_API_URL=self.hub.url,
            GITHUB_WEB_URL=self.hub.url, LOCAL_AI="kiro", GROUP_DELAY_SECONDS=1, UNPACK_STATE_DIR=self.tmp / "state",
            UNPACK_CONFIG_PATH=self.tmp / "unpack/config.json", UNPACK_KIRO_BIN=fake_kiro(tmp / "server-bin", self.kiro_log))
        try:
            subprocess.run([sys.executable, "-m", "alembic", "-c", "server/alembic.ini", "upgrade", "head"], cwd=ROOT, env=self.env, check=True, capture_output=True)
            self.start()
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _sql(*lines: str) -> None:
        conn = psycopg2.connect(host="localhost", port=5432, user="unpack", password="unpackpass", dbname="postgres")
        conn.autocommit = True
        with conn.cursor() as cur:
            for line in lines:
                cur.execute(line)
        conn.close()

    def _spawn(self, name: str, *args: str) -> None:
        with (self.tmp / f"{name}.log").open("ab") as log:
            self.programs[name] = subprocess.Popen([sys.executable, "-m", *args], cwd=self.tmp, env=self.env, stdout=log, stderr=log)

    def start(self) -> None:
        self._spawn("api", "uvicorn", "server.app.main:app", "--port", str(self.port), "--log-level", "warning")
        self._spawn("worker", "server.app.jobs.worker")

        def _ready() -> bool:
            try:
                return httpx.get(f"{self.url}/readyz", timeout=5).status_code == 200
            except httpx.HTTPError:
                return False
        until(_ready, 40, lambda: f"the server did not start: {self.logs()[-3000:]}")

    def stop(self) -> None:
        for p in self.programs.values():
            p.send_signal(signal.SIGTERM)
        for p in self.programs.values():
            try:
                p.wait(15)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        self.programs = {}

    def logs(self) -> str:
        """What the programs wrote, and the jobs of the worker."""
        with psycopg2.connect(self.env["DATABASE_URL"]) as conn, conn.cursor() as cur:
            cur.execute("SELECT id, type, status, attempts, created_at::time, run_after::time, last_error FROM jobs ORDER BY id")
            jobs = "\n".join(" ".join(map(str, row)) for row in cur.fetchall())
        return "\n".join([*(p.read_text(errors="replace") for p in self.tmp.glob("*.log")), jobs])

    def close(self) -> None:
        self.stop()
        self.hub.close()
        self._sql(f'DROP DATABASE IF EXISTS "{self.db}" WITH (FORCE)')

    def browser(self, login: str | None = None) -> httpx.Client:
        """A browser. With a name, the person first signs in through GitHub."""
        web = httpx.Client(base_url=self.url, headers={"X-Unpack": "1"}, timeout=30)
        if login:
            self.hub.person = login
            assert web.get("/auth/login", params={"next": "/api/me"}, follow_redirects=True).json()["login"] == login
        return web


def fake_programs(folder: Path) -> str:
    """A PATH with git and a made-up systemctl, so that no real background service is touched."""
    folder.mkdir(exist_ok=True)
    for name in ("git", "sh", "tar", "sed", "cat"):
        if not (folder / name).exists():
            (folder / name).symlink_to(next(p for d in os.environ["PATH"].split(":") if (p := Path(d) / name).exists()))
    for name in ("systemctl", "launchctl", "notify-send", "osascript"):
        (folder / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "{folder}/calls.log"\ncase "$*" in *is-active*) exit 3;; esac\n')
        (folder / name).chmod(0o755)
    return str(folder)


def fake_kiro(folder: Path, log: Path) -> Path:
    path = folder / "kiro-cli"
    path.write_text(f'#!/bin/sh\nFAKE_KIRO_LOG="{log}" exec "{sys.executable}" "{Path(__file__).with_name("fake_kiro.py")}" "$@"\n')
    path.chmod(0o755)
    return path


class Computer:
    """A person's laptop with Kiro, a repository and the laptop program."""

    def __init__(self, tmp: Path, name: str, server: str) -> None:
        self.home = tmp / name
        self.home.mkdir()
        self.server, self.kiro, self.kiro_log = server, self.home / ".kiro", tmp / f"{name}-kiro.log"
        self.bin = tmp / f"{name}-bin"
        self.env = clean_env(HOME=self.home, PATH=fake_programs(self.bin), UNPACK_KIRO_BIN=fake_kiro(self.bin, self.kiro_log), UNPACK_SERVER=server,
                             UNPACK_STATE_DIR=self.home / "state/unpack", UNPACK_CONFIG_PATH=self.home / "conf/unpack/config.json",
                             UNPACK_HOME=self.home / "unpack-home", PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
        self.repo = self.home / "shop"

    def clone(self, files: dict[str, str]) -> None:
        replay.make_repo(self.repo, files)

    def session(self, name: str, sid: str | None = None, age: float = 1000, at: str | None = None) -> str:
        """Kiro writes a session: the stored one, perhaps under another id and at another time."""
        mock = replay.load(name)
        more = {"id": sid} if sid else {}
        return replay.write_session(self.kiro, self.repo, mock, age, **more | {"createdAt": at or days_ago(1)}).name

    def unpack(self, *args: str, ok: bool = True, typed: str | None = None) -> str:
        res = subprocess.run([sys.executable, "-m", "cli", *args], cwd=self.repo if self.repo.exists() else self.home, env=self.env, input=typed,
                             capture_output=True, text=True, timeout=90, check=False)
        out = res.stdout + res.stderr
        assert (res.returncode == 0) is ok, f"unpack {' '.join(args)} ended with {res.returncode}:\n{out}"
        return out

    def sign_in(self, web: httpx.Client, team: str | None = None, *more: str) -> None:
        """`unpack login`, approved by a person in the browser."""
        p = subprocess.Popen([sys.executable, "-m", "cli", "login", "--no-browser", *more], cwd=self.home, env=self.env, stdout=subprocess.PIPE, text=True)
        assert p.stdout
        text = ""
        while not (found := re.search(r"shows this code: (\S+)", text)):
            line = p.stdout.readline()
            assert line, f"no code was shown: {text}"
            text += line
        path = f"/api/device-requests/{found[1]}"
        assert web.get(path).status_code == 200
        assert web.post(path, json={"approve": True, "team": team}).status_code == 200
        out, _ = p.communicate(timeout=40)
        assert p.returncode == 0 and "Signed in." in out

    def asked(self) -> list[str]:
        """The kinds of questions Kiro got."""
        lines = self.kiro_log.read_text().splitlines() if self.kiro_log.exists() else []
        assert not [x for x in lines if x.startswith("NO ANSWER")], lines
        return [x for x in lines if x != "delete"]


def issue_of(web: httpx.Client, kind: str) -> dict:
    [repo] = web.get("/api/repos").json()
    found = web.get(f"/api/repos/{repo['id']}").json()["issues"]
    return next((i for i in found if i["type"] == kind), {})


@pytest.fixture
def computer(tmp_path):
    return lambda name, stack: Computer(tmp_path, name, stack.url)


@pytest.fixture
def stack(tmp_path):
    """A server on a person's own computer. Everyone who opens it is that person."""
    made = Stack(tmp_path)
    yield made
    made.close()
    assert made.hub.unexpected == [], "the server asked GitHub for something that the stand-in doesn't know"


@pytest.fixture
def shared(tmp_path):
    """A server for many people, who sign in through GitHub."""
    made = Stack(tmp_path, one_person=False)
    web = made.browser()
    form = web.post("/api/setup/github", json={}).json()
    back = httpx.post(form["action"], data={"manifest": form["manifest"]}).headers["location"]
    assert web.get(back).headers["location"].startswith("/auth/github/install")
    yield made
    made.close()
    assert made.hub.unexpected == []
