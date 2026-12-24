"""A made-up computer for the laptop program: its own home folder, a repository, Kiro sessions and an Unpack server that only listens."""

from __future__ import annotations

import gzip
import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from cli import auth, paths
from tests.kiro_log import STEERING, Log

SECRET = "sk_live_" + "4eC39HqLyjWDarjtT1zdp7dc"


@pytest.fixture
def home(tmp_path, monkeypatch):
    for k, v in {"HOME": tmp_path, "UNPACK_STATE_DIR": tmp_path / "state", "UNPACK_CONFIG_PATH": tmp_path / "conf/unpack/config.json",
                 "UNPACK_KIRO_DIR": tmp_path / "kiro", "UNPACK_HOME": tmp_path / "unpack-home", "UNPACK_KIRO_BIN": tmp_path / "no-kiro"}.items():
        monkeypatch.setenv(k, str(v))
    monkeypatch.delenv("UNPACK_SERVER", raising=False)
    monkeypatch.setattr(auth, "_keyring", lambda: None)
    return tmp_path


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "shop"
    (root / ".kiro/steering").mkdir(parents=True)
    (root / ".kiro/steering/rules.md").write_text("---\ninclusion: always\n---\n" + STEERING["text"])
    (root / ".env").write_text(f"PAY_KEY={SECRET}\nODD_VALUE=blue-kettle-mountain-77\n")
    (root / "Makefile").write_text("test:\n\tpytest\n")
    for args in (["init", "-q"], ["remote", "add", "origin", "https://ana:tok@github.com/acme/shop.git"], ["add", ".kiro", "Makefile"],
                 ["-c", "user.name=a", "-c", "user.email=a@b.c", "commit", "-qm", "x"]):
        subprocess.run(["git", *args], cwd=root, check=True)
    return root


def write(tmp: Path, repo: Path, log: Log, sid: str = "sess_1", age: float = 0) -> Path:
    folder = tmp / "kiro/sessions/k1" / sid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "session.json").write_text(json.dumps(log.meta | {"id": sid, "workspacePaths": [str(repo)]}))
    (folder / "messages.jsonl").write_text("\n".join(log.lines) + "\n")
    when = time.time() - age
    for f in (folder / "messages.jsonl", folder / "session.json"):
        os.utime(f, (when, when))
    return folder


def session() -> Log:
    return Log().user("Check the tests").steering().sh("pytest -q", "3 passed").say(f"Used {SECRET} and blue-kettle-mountain-77.").end()


class Server:
    """A made-up Unpack server. `answers` maps a path start to a list of (status, body); the last one repeats."""

    def __init__(self) -> None:
        self.answers: dict[str, list] = {}
        self.seen: list[tuple[str, str, dict, object]] = []
        self.delay = 0.0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _do(self) -> None:
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                outer.seen.append((self.command, self.path, dict(self.headers), json.loads(raw) if raw else None))
                time.sleep(outer.delay)
                queue = next((v for k, v in outer.answers.items() if self.path.startswith(k)), [(200, {})])
                status, body = queue.pop(0) if len(queue) > 1 else queue[0]
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_PUT = do_POST = _do

            def log_message(self, *args) -> None:
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def puts(self) -> list:
        return [s for s in self.seen if s[0] == "PUT"]


@pytest.fixture
def server():
    s = Server()
    paths.save_config(server=s.url, ai=False)
    auth.TokenStore(s.url).save({"access_token": "a1", "refresh_token": "r1", "expires_at": time.time() + 3600})
    yield s
    s.http.shutdown()
