"""Stands in for GitHub: its website as far as sign-in and app creation go, and its API with branches, files and pull requests."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlencode, urlparse

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

PEM = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
REPO = "/repos/acme/shop"


class FakeGitHub:
    def __init__(self) -> None:
        self.files: dict[str, dict[str, str]] = {"main": {}}
        self.pulls: list[dict[str, Any]] = []
        self.people = {"ana": 101, "ben": 102, "eve": 103}
        self.person = "ana"  # who is signed in on GitHub's website now
        self.writers = {"ana"}
        self.home = ""  # the address of the Unpack server
        self.unexpected: list[str] = []
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), type("Handler", (_Handler,), {"hub": self}))
        self.url = f"http://localhost:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def website(self, path: str, ask: dict[str, str], form: dict[str, str]) -> str | None:
        """Where the person ends up after pressing the button on this page."""
        if path == "/settings/apps/new":
            return f"{json.loads(form['manifest'])['redirect_url']}?{urlencode({'code': 'manifestcode1', 'state': ask['state']})}"
        if path == "/apps/unpack-test/installations/new":
            return f"{self.home}/auth/github/installed?installation_id=77&setup_action=install"
        if path == "/login/oauth/authorize" and ask["client_id"] == "Iv1.test":
            return f"{ask['redirect_uri']}?{urlencode({'code': self.person, 'state': ask['state']})}"
        return None

    def api(self, method: str, path: str, ask: dict[str, str], body: dict[str, Any], token: str) -> tuple[int, Any]:
        if path == "/app-manifests/manifestcode1/conversions":
            return 201, {"id": 7, "slug": "unpack-test", "name": "Unpack test", "pem": PEM, "client_id": "Iv1.test", "client_secret": "client-secret",
                         "webhook_secret": "hook-secret"}
        if path == "/login/oauth/access_token":
            return 200, {"access_token": f"user-{body['code']}"} if body["client_secret"] == "client-secret" else {"error": "bad"}
        if path == "/user":
            login = token.removeprefix("user-")
            return 200, {"id": self.people[login], "login": login, "avatar_url": None}
        if path == f"{REPO}/installation":
            return 200, {"id": 77}
        if path == "/app/installations/77/access_tokens":
            return 201, {"token": "installation", "expires_at": "2099-01-01T00:00:00Z"}
        if token != "installation":
            return 401, {}
        if path.startswith(f"{REPO}/collaborators/"):
            login = path.split("/")[5]
            return 200, {"permission": "write" if login in self.writers else "read", "user": {"id": self.people[login]}}
        if path == REPO:
            return 200, {"default_branch": "main"}
        if path.startswith(f"{REPO}/git/ref/heads/"):
            return 200, {"object": {"sha": path.rsplit("/", 1)[1]}}
        if path == f"{REPO}/git/refs":
            name = body["ref"].removeprefix("refs/heads/")
            if name in self.files:
                return 422, {}
            self.files[name] = dict(self.files[body["sha"]])
            return 201, {}
        if path.startswith(f"{REPO}/contents/"):
            file = unquote(path.removeprefix(f"{REPO}/contents/"))
            if method == "PUT":
                if body["branch"] == "main":
                    return 403, {"message": "Unpack must never write to main"}
                self.files[body["branch"]][file] = base64.b64decode(body["content"]).decode()
                return 200, {}
            text = self.files.get(ask["ref"], {}).get(file)
            return (404, {}) if text is None else (200, {"content": base64.b64encode(text.encode()).decode(), "sha": "blob"})
        if path == f"{REPO}/pulls" and method == "POST":
            n = len(self.pulls) + 1
            self.pulls.append(body | {"number": n, "html_url": f"https://github.com/acme/shop/pull/{n}", "state": "open", "merged": False, "merge_commit_sha": None})
            return 201, self.pulls[-1]
        if path.startswith(f"{REPO}/pulls/"):
            return 200, self.pulls[int(path.rsplit("/", 1)[1]) - 1]
        return 500, {}

    def merge(self, number: int) -> None:
        """A person merges the pull request, and GitHub tells the server."""
        pull = self.pulls[number - 1]
        self.files["main"] = dict(self.files[pull["head"]])
        pull |= {"state": "closed", "merged": True, "merge_commit_sha": "main"}
        body = json.dumps({"action": "closed", "pull_request": pull, "repository": {"full_name": "acme/shop"}, "installation": {"id": 77}}).encode()
        urllib.request.urlopen(urllib.request.Request(f"{self.home}/api/v1/github/webhook", data=body, headers={
            "Content-Type": "application/json", "X-GitHub-Event": "pull_request",
            "X-Hub-Signature-256": "sha256=" + hmac.new(b"hook-secret", body, hashlib.sha256).hexdigest()}), timeout=20).close()


class _Handler(BaseHTTPRequestHandler):
    hub: FakeGitHub

    def _do(self) -> None:
        url = urlparse(self.path)
        ask = {k: v[0] for k, v in parse_qs(url.query).items()}
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        form = {k: v[0] for k, v in parse_qs(raw).items()} if "urlencoded" in (self.headers.get("Content-Type") or "") else {}
        if to := self.hub.website(url.path, ask, form):
            self.send_response(302)
            self.send_header("Location", to)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        token = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
        try:
            status, out = self.hub.api(self.command, url.path, ask, json.loads(raw or "{}"), token)
        except Exception as exc:
            status, out = 500, {"error": repr(exc)}
        if status == 500:
            self.hub.unexpected.append(f"{self.command} {self.path} {out}")
        data = json.dumps(out).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = _do

    def log_message(self, *_: Any) -> None:
        pass
