"""Connecting GitHub: creating the app, signing in, installing it and following pull requests, against a made-up GitHub."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import select, text

from server.app import services
from server.app.analysis import fix as fixes
from server.app.config import settings
from server.app.db import session_scope
from server.app.jobs.handlers import dispatch
from server.app.main import app
from server.app.models import Repo

from .payload import rule_break, send, upload
from .test_issues import GOOD, RAW, GitHub, _snapshot, ai  # noqa: F401  (a fixture)

PEM = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
LOCAL = "http://localhost:8000"


class Hub(GitHub):
    """GitHub's website and API as far as sign-in and app creation go."""

    def __init__(self) -> None:
        super().__init__()
        self.codes = {"manifestcode1"}
        self.state: dict = {"state": "open", "merged": False}
        self.gone = False

    def handle(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if self.gone and path.endswith(("/installation", "/access_tokens")):
            return httpx.Response(401, json={})
        if path.startswith("/app-manifests/"):
            code = path.split("/")[2]
            if code not in self.codes:
                return httpx.Response(404, json={})
            self.codes.remove(code)
            return httpx.Response(201, json={"id": 7, "slug": "unpack-x", "name": "Unpack x", "pem": PEM, "client_id": "Iv1.a", "client_secret": "s3cret-value",
                                             "webhook_secret": None})
        if path == "/login/oauth/access_token":
            return httpx.Response(200, json={"access_token": "u"} if json.loads(req.content)["client_secret"] == "s3cret-value" else {"error": "x"})
        if path == "/user":
            return httpx.Response(200, json={"id": 101, "login": "octo", "avatar_url": None})
        if req.method == "GET" and "/pulls/" in path:
            return httpx.Response(200, json=self.state | {"number": 1, "html_url": "x", "merge_commit_sha": "m1"})
        return super().handle(req)


@pytest.fixture
def hub():
    made = Hub()
    services.set_transport(httpx.MockTransport(made.handle))
    yield made
    services.set_transport(None)


@pytest.fixture
def local(monkeypatch, db_ready):
    monkeypatch.setattr(settings, "UNPACK_BASE_URL", LOCAL)
    monkeypatch.setattr(settings, "DEV_VIEWER_LOGIN", "local")


@pytest.fixture
async def browser(local):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=LOCAL, headers={"X-Unpack": "1"}) as c:
        yield c


async def _create(web, **body) -> httpx.Response:
    return await web.post("/api/setup/github", json=body)


def _state(made: httpx.Response) -> str:
    return parse_qs(urlparse(made.json()["action"]).query)["state"][0]


async def _connect(web, next_: str = "/settings") -> None:
    """The whole way, as the browser goes it."""
    made = await _create(web, next=next_)
    res = await web.get("/auth/github/created", params={"code": "manifestcode1", "state": _state(made)})
    assert res.headers["location"].startswith("/auth/github/install?"), res.headers["location"]
    res = await web.get(res.headers["location"])
    assert res.headers["location"] == "https://github.com/apps/unpack-x/installations/new"
    res = await web.get("/auth/github/installed", params={"installation_id": "666", "setup_action": "install"})
    assert res.headers["location"].startswith("/auth/login?")
    res = await web.get(res.headers["location"])
    ask = parse_qs(urlparse(res.headers["location"]).query)
    assert ask["client_id"] == ["Iv1.a"] and ask["redirect_uri"] == [f"{LOCAL}/auth/callback"]
    res = await web.get("/auth/callback", params={"code": "c", "state": ask["state"][0]})
    assert res.headers["location"] == next_, res.text


async def test_one_button_connects_a_local_server(browser, hub) -> None:
    before = (await browser.get("/api/github")).json()
    assert before["app"] is None and before["can_create"] and before["account"] is None
    made = await _create(browser)
    manifest = json.loads(made.json()["manifest"])
    assert made.json()["action"].startswith("https://github.com/settings/apps/new?state=")
    assert manifest["default_permissions"] == {"contents": "write", "pull_requests": "write", "metadata": "read"}
    assert not manifest["public"] and "hook_attributes" not in manifest and "default_events" not in manifest  # GitHub can't reach localhost
    assert "/organizations/acme/settings/apps/new" in (await _create(browser, organization="acme")).json()["action"]
    assert (await _create(browser, organization="a/../b")).status_code == 400

    await _connect(browser)
    after = (await browser.get("/api/github")).json()
    assert after["app"]["name"] == "unpack-x" and after["account"] == "octo" and not after["can_create"]
    assert (await browser.get("/api/me")).json()["login"] == "local"  # still the same person, with the same sessions
    assert (await _create(browser)).json()["error"]["code"] == "already_set_up"
    async with session_scope() as db:
        stored = b"".join((await db.execute(text("SELECT value FROM server_settings"))).scalars())
    assert b"s3cret-value" not in stored and b"PRIVATE KEY" not in stored
    assert (await browser.delete("/api/setup/github")).status_code == 204
    assert (await browser.get("/api/github")).json()["can_create"]


async def test_forged_and_repeated_answers_are_refused(browser, hub) -> None:
    made = await _create(browser)
    state = _state(made)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=LOCAL) as other:  # another browser has no cookie
        res = await other.get("/auth/github/created", params={"code": "manifestcode1", "state": state})
        assert res.headers["location"] == "/setup?problem=expired"
    res = await browser.get("/auth/callback", params={"code": "c", "state": state})  # a ticket for one thing is no ticket for another
    assert res.status_code == 400
    res = await browser.get("/auth/github/created", params={"code": "../../user", "state": state})
    assert res.headers["location"] == "/setup?problem=expired"
    state = _state(await _create(browser))
    assert (await browser.get("/auth/github/created", params={"code": "unknown-code", "state": state})).headers["location"] == "/setup?problem=github"
    assert (await browser.get("/auth/github/created", params={"code": "manifestcode1", "state": state})).headers["location"] == "/setup?problem=expired"
    assert "manifestcode1" in hub.codes
    assert (await browser.get("/auth/github/install", params={"next": "//evil.example"})).status_code == 400


async def test_a_public_server_needs_the_setup_code(anon, ana, hub, monkeypatch) -> None:
    assert (await _create(anon)).status_code == 403
    monkeypatch.setattr(settings, "SETUP_CODE", "a-long-enough-setup-code")
    assert (await _create(ana.web, code="wrong")).status_code == 403
    made = await _create(anon, code="a-long-enough-setup-code")
    manifest = json.loads(made.json()["manifest"])
    assert manifest["public"] and manifest["hook_attributes"]["url"] == "https://unpack.test/api/v1/github/webhook"
    assert (await ana.web.delete("/api/setup/github")).status_code == 403
    assert (await anon.get("/auth/login")).headers["location"] == "/setup"


async def test_a_local_server_answers_only_to_its_own_name(browser) -> None:
    assert (await browser.get("/api/me")).status_code == 200
    assert (await browser.get("/api/me", headers={"Host": "evil.example:8000"})).status_code == 400


async def _local_issue(browser, ai) -> tuple[str, str]:  # noqa: F811
    from server.app.analysis.group import group_repo
    from server.app.models import User

    from .conftest import Person

    await browser.get("/api/me")
    async with session_scope() as db:
        uid = (await db.execute(select(User.id))).scalar_one()
    laptop = await Person(uid, "local", "").laptop()
    laptop.base_url = LOCAL
    for i in range(3):
        res = await send(laptop, upload(rule_break(), sid=f"sess_{i}", snapshot=_snapshot()), f"sess_{i}")
        assert res.status_code == 200, res.text
    async with session_scope() as db:
        await group_repo(db, 1)
    ai.reply = GOOD
    assert await fixes.suggest_fix(1) == "created"
    rid = (await browser.get("/api/repos")).json()[0]["id"]
    iid = (await browser.get(f"/api/repos/{rid}")).json()["issues"][0]["id"]
    return iid, (await browser.get(f"/api/issues/{iid}")).json()["fix"]["id"]


async def test_each_missing_step_says_what_to_press_and_a_merge_is_noticed(browser, hub, ai) -> None:  # noqa: F811
    iid, fid = await _local_issue(browser, ai)

    async def _open() -> dict:
        return (await browser.post(f"/api/issues/{iid}/pull", json={"fix": fid})).json()

    err = (await _open())["error"]
    assert err["code"] == "app_not_set_up" and err["details"]["link"] == f"/setup?next=/issues/{iid}"
    made = await _create(browser)
    await browser.get("/auth/github/created", params={"code": "manifestcode1", "state": _state(made)})
    err = (await _open())["error"]
    assert err["code"] == "account_not_connected" and err["details"]["link"] == f"/auth/login?next=/issues/{iid}"
    hub.codes.add("manifestcode1")
    await browser.delete("/api/setup/github")
    await _connect(browser, f"/issues/{iid}")
    hub.installed = False
    err = (await _open())["error"]
    assert err["code"] == "app_not_installed" and err["details"]["link"] == f"/auth/github/install?next=/issues/{iid}"
    assert (await browser.get("/api/github")).json()["repos"] == [{"name": "acme/shop", "installed": False}]
    hub.installed, hub.gone = True, True
    assert (await _open())["error"]["details"]["link"] == "/settings" and "deleted" in (await browser.get("/api/github")).json()["problem"]
    hub.gone = False
    assert (await _open())["state"] == "open"

    # Nobody can reach a local server from outside, so the worker asks.
    await dispatch("follow_pulls", {})
    assert (await browser.get(f"/api/issues/{iid}")).json()["pulls"][0]["state"] == "open"
    hub.state = {"state": "closed", "merged": False}
    await dispatch("follow_pulls", {})
    assert (await browser.get(f"/api/issues/{iid}")).json()["pulls"][0]["state"] == "closed"
    assert (await _open())["error"]["code"] == "closed_before"
    hub.state = {"state": "closed", "merged": True}
    hub.files["m1"] = RAW.replace("directly.", "directly, ever.", 1)
    await dispatch("follow_pulls", {})
    issue = (await browser.get(f"/api/issues/{iid}")).json()
    assert issue["status"] == "fixed" and issue["pulls"][0]["state"] == "merged"


@pytest.mark.parametrize(("owner", "url", "yes"), [
    ("acme", None, True), ("acme", "git@github.com:acme/shop.git", True), ("acme", "https://github.com/acme/shop", True),
    ("acme", "ssh://git@github.com/acme/shop", True), ("acme", "https://gitlab.com/acme/shop", False), ("local", None, False),
    ("acme", "https://evil.example/github.com/shop", False),
])
def test_only_github_repositories_get_pull_requests(owner, url, yes) -> None:
    from server.app.github.pulls import on_github

    assert on_github(Repo(owner=owner, name="shop", remote_url=url)) is yes
