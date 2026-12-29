"""Made-up AI and GitHub for tests that run inside one process."""

from __future__ import annotations

import base64
import json

import httpx
import pytest

from server.app import services
from server.app.analysis import llm
from server.app.config import settings
from server.app.github.service import GitHubService
from tests.kiro_log import STEERING

RAW = "---\ninclusion: always\n---\n" + STEERING["text"]


@pytest.fixture
def ai(monkeypatch):
    """A made-up AI service. Tests set `ai.reply`."""
    class AI:
        def __init__(self) -> None:
            self.reply: dict = {}
            self.prompts: list[str] = []

        def handle(self, request: httpx.Request) -> httpx.Response:
            self.prompts.append(json.loads(request.content)["messages"][0]["content"])
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(self.reply)}}],
                                             "usage": {"prompt_tokens": 1000, "completion_tokens": 100}})

    made = AI()
    monkeypatch.setattr(settings, "LLM_API_KEY", "k")
    llm.set_transport(httpx.MockTransport(made.handle))
    yield made
    llm.set_transport(None)


class GitHub:
    """Just enough of GitHub's API."""

    def __init__(self, raw: str = RAW) -> None:
        self.files = {"main": raw}
        self.pulls: list[dict] = []
        self.calls: list[str] = []
        self.installed, self.permission, self.user_id = True, "write", 101
        self.refuse_branch = False
        self.repo = "acme/shop"
        self.errors: dict[str, int] = {}  # a part of the address -> the error it answers with

    def handle(self, req: httpx.Request) -> httpx.Response:
        path, body = req.url.path, json.loads(req.content or b"{}")
        self.calls.append(f"{req.method} {path}")
        for part, code in self.errors.items():
            if part in f"{req.method} {path}":
                return httpx.Response(code, json={})
        base = f"/repos/{self.repo}"
        if path == f"{base}/installation":
            return httpx.Response(200 if self.installed else 404, json={"id": 77})
        if path.endswith("/access_tokens"):
            return httpx.Response(201, json={"token": "t", "expires_at": "2099-01-01T00:00:00Z"})
        if "/collaborators/" in path:
            return httpx.Response(200, json={"permission": self.permission, "user": {"id": self.user_id}})
        if path == base:
            return httpx.Response(200, json={"default_branch": "main"})
        if path == f"{base}/git/ref/heads/main":
            return httpx.Response(200, json={"object": {"sha": "main"}})
        if path == f"{base}/git/refs":
            name = body["ref"].removeprefix("refs/heads/")
            if name in self.files or self.refuse_branch:
                return httpx.Response(422, json={})
            self.files[name] = self.files["main"]
            return httpx.Response(201, json={})
        if "/contents/" in path and req.method == "GET":
            ref = req.url.params["ref"]
            if ref not in self.files:
                return httpx.Response(404, json={})
            return httpx.Response(200, json={"content": base64.b64encode(self.files[ref].encode()).decode(), "sha": "blob"})
        if "/contents/" in path:
            assert body["branch"] != "main"
            self.files[body["branch"]] = base64.b64decode(body["content"]).decode()
            return httpx.Response(200, json={})
        if path == f"{base}/pulls" and req.method == "POST":
            self.pulls.append(body)
            return httpx.Response(201, json={"number": len(self.pulls), "html_url": f"https://github.com/{self.repo}/pull/{len(self.pulls)}"})
        if path == f"{base}/pulls":
            head = req.url.params["head"].removeprefix("acme:")
            return httpx.Response(200, json=[{"number": n, "html_url": f"https://github.com/{self.repo}/pull/{n}"} for n, p in enumerate(self.pulls, 1) if p["head"] == head])
        return httpx.Response(500, json={"unexpected": path})


@pytest.fixture
def github(monkeypatch, tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    hub = GitHub()
    monkeypatch.setattr(settings, "GITHUB_APP_ID", "1")
    monkeypatch.setattr(settings, "GITHUB_WEBHOOK_SECRET", "hook")
    (tmp_path / "app.pem").write_text(pem)
    monkeypatch.setattr(settings, "GITHUB_APP_PRIVATE_KEY_PATH", str(tmp_path / "app.pem"))
    services.set_github(GitHubService("https://api.github.test", "1", pem, httpx.MockTransport(hub.handle)))
    yield hub
    services.set_github(None)
