"""Who may do what, for every route."""

from __future__ import annotations

import pytest
from fastapi.routing import APIRoute

from server.app.config import Settings
from server.app.db import get_db
from server.app.deps import GUARDS, PUBLIC_ROUTES
from server.app.main import app

from .conftest import make_team
from .payload import rule_break, send, upload


def _routes() -> list[APIRoute]:
    out, todo = [], list(app.routes)
    while todo:
        r = todo.pop()
        if isinstance(r, APIRoute):
            out.append(r)
        else:
            inner = getattr(r, "original_router", None) or getattr(r, "router", None)
            todo += list(getattr(inner, "routes", []))
    return out


def _guards(route: APIRoute) -> set:
    found, todo = set(), [route.dependant]
    while todo:
        d = todo.pop()
        found.add(d.call)
        todo += d.dependencies
    return found & set(GUARDS)


def test_every_route_has_an_access_rule() -> None:
    routes = _routes()
    assert len(routes) > 35
    open_routes = {r.path for r in routes if not _guards(r)}
    assert open_routes <= PUBLIC_ROUTES, open_routes - PUBLIC_ROUTES


def test_every_route_stores_its_changes_before_it_answers() -> None:
    late, todo = set(), [(r.path, r.dependant) for r in _routes()]
    while todo:
        path, d = todo.pop()
        if d.call is get_db and d.scope != "function":
            late.add(path)
        todo += [(path, inner) for inner in d.dependencies]
    assert not late, "use DB from server/app/db.py"


async def _world(ana, ben, monkeypatch):
    """Ana is admin and ben is a member of one team. Ana sent sessions that make an issue."""
    from server.app.analysis.group import group_repo
    from server.app.db import session_scope

    team = await make_team("Shop", ana, ben)
    laptop = await ana.laptop(team)
    for i in range(3):
        res = await send(laptop, upload(rule_break(), sid=f"sess_{i}"), f"sess_{i}")
        assert res.status_code == 200, res.text
    async with session_scope() as db:
        await group_repo(db, 1)
    sessions = (await ana.web.get("/api/sessions")).json()["sessions"]
    detail = (await ana.web.get(f"/api/sessions/{sessions[0]['id']}")).json()
    repo = sessions[0]["repo"]["id"]
    issue = (await ana.web.get(f"/api/repos/{repo}")).json()["issues"][0]["id"]
    invite = (await ana.web.post(f"/api/teams/{team}/invites", json={})).json()["id"]
    device = (await ana.web.get("/api/devices")).json()[0]["id"]
    return {"team_id": team, "session_id": sessions[0]["id"], "finding_id": detail["findings"][0]["id"], "repo_id": repo, "issue_id": issue,
            "invite_id": invite, "device_id": device, "login": "ben", "code": "BBBB-BBBB", "external_id": "sess_0"}


# method, path, body, and the status for: member (ben), stranger (eve)
OWNER_ONLY = [
    ("GET", "/api/sessions/{session_id}", None), ("DELETE", "/api/sessions/{session_id}", None),
    ("PATCH", "/api/sessions/{session_id}/findings/{finding_id}", {"wrong": True}),
    ("PATCH", "/api/devices/{device_id}", {}), ("DELETE", "/api/devices/{device_id}", None),
]
TEAM = [
    ("GET", "/api/teams/{team_id}", None), ("GET", "/api/repos/{repo_id}", None), ("GET", "/api/issues/{issue_id}", None),
    ("PATCH", "/api/issues/{issue_id}", {"status": "open"}), ("POST", "/api/repos/{repo_id}/analyse", None),
]
TEAM_OTHER = [  # members reach these, and then something else stops them
    ("POST", "/api/issues/{issue_id}/fix", None), ("POST", "/api/issues/{issue_id}/pull", {"fix": "x"}),
]
ADMIN = [
    ("DELETE", "/api/teams/{team_id}?confirm=Shop", None), ("PATCH", "/api/teams/{team_id}", {"auto_update": True}),
    ("POST", "/api/teams/{team_id}/invites", {}), ("DELETE", "/api/teams/{team_id}/invites/{invite_id}", None),
    ("PATCH", "/api/teams/{team_id}/members/{login}", {"role": "admin"}), ("DELETE", "/api/teams/{team_id}/repos/{repo_id}", None),
    ("GET", "/api/teams/{team_id}/log", None),
]
SELF = [  # act only on the signed-in person's own data
    ("GET", "/api/me", None), ("PATCH", "/api/me/settings", {}), ("DELETE", "/api/me?confirm=x", None), ("GET", "/api/me/export", None),
    ("GET", "/api/sessions", None), ("GET", "/api/devices", None), ("GET", "/api/repos", None), ("GET", "/api/github", None), ("POST", "/api/teams", {"name": "X"}),
    ("POST", "/api/join", {"code": "nope"}), ("GET", "/api/device-requests/{code}", None),
    ("POST", "/api/device-requests/{code}", {"approve": True}), ("DELETE", "/api/teams/{team_id}/members/{login}", None),
]
DEVICE = [("PUT", "/api/v1/sessions/{external_id}", {}), ("GET", "/api/v1/cli/config", None), ("POST", "/api/v1/credits", {"days": {}}), ("POST", "/api/v1/device/logout", None)]


def test_the_lists_above_cover_every_route() -> None:
    listed = {(m, p.split("?")[0]) for m, p, _ in [*OWNER_ONLY, *TEAM, *TEAM_OTHER, *ADMIN, *SELF, *DEVICE]}
    real = {(m, r.path) for r in _routes() for m in r.methods - {"HEAD"} if r.path not in PUBLIC_ROUTES}
    assert listed == real


async def test_every_route_by_role(ana, ben, eve, anon, monkeypatch) -> None:
    ids = await _world(ana, ben, monkeypatch)

    async def _status(client, method, path, body) -> int:
        return (await client.request(method, path.format(**ids), json=body)).status_code

    for m, p, b in [*OWNER_ONLY, *TEAM, *TEAM_OTHER, *ADMIN, *SELF, *DEVICE]:
        assert await _status(anon, m, p, b) == 401, ("signed out", m, p)
    for m, p, b in [*OWNER_ONLY, *TEAM, *TEAM_OTHER, *ADMIN]:
        assert await _status(eve.web, m, p, b) == 404, ("stranger", m, p)
    assert await _status(eve.web, "DELETE", "/api/teams/{team_id}/members/{login}", None) == 404
    for m, p, b in OWNER_ONLY:
        assert await _status(ben.web, m, p, b) == 404, ("another member", m, p)
    for m, p, b in ADMIN:
        assert await _status(ben.web, m, p, b) == 403, ("member", m, p)
    for m, p, b in TEAM:
        assert await _status(ben.web, m, p, b) == 200, ("member", m, p)
        assert await _status(ana.web, m, p, b) == 200, ("admin", m, p)
    for m, p, b in DEVICE:  # a browser cookie is no laptop sign-in
        assert await _status(ana.web, m, p, b) == 401
    # A real id and a made-up one look the same to a stranger.
    real = await eve.web.get(f"/api/sessions/{ids['session_id']}")
    fake = await eve.web.get("/api/sessions/AAAAAAAAAAAAAAAAAAAAAA")
    assert (real.status_code, real.json()) == (fake.status_code, fake.json())
    for m, p, b in reversed(ADMIN):
        assert await _status(ana.web, m, p, b) in (200, 204), ("admin", m, p)


async def test_team_sees_evidence_but_no_names_or_sessions(ana, ben, monkeypatch) -> None:
    ids = await _world(ana, ben, monkeypatch)
    res = await ben.web.get(f"/api/issues/{ids['issue_id']}")
    body = res.json()
    assert body["sessions"] == 3 and body["people"] == 1
    assert body["evidence"][0]["session"] is None and "pytest" in body["evidence"][0]["title"] + body["evidence"][0]["detail"]
    assert "ana" not in res.text
    assert (await ben.web.get("/api/sessions")).json()["sessions"] == []


async def test_other_websites_cannot_use_the_cookie(ana) -> None:
    res = await ana.web.post("/api/teams", json={"name": "X"}, headers={"X-Unpack": ""})
    assert res.status_code == 403


def _settings(**kw) -> Settings:
    good = {"UNPACK_BASE_URL": "https://unpack.example", "DATABASE_URL": "x", "SESSION_SECRET": "s" * 40, "GITHUB_CLIENT_ID": "a",
            "GITHUB_CLIENT_SECRET": "b", "TOKEN_ENCRYPTION_KEY": "Yx4bq7Pn1hjVQ1xq0mD3xV0aXlYl7vHk1m3Pz0cQe6U=", "DEV_VIEWER_LOGIN": "",
            "GITHUB_APP_ID": ""}
    return Settings(_env_file=None, **(good | kw))


def test_local_sign_in_shortcut_never_runs_on_a_public_server() -> None:
    assert _settings().required_problems() == []
    assert "localhost" in _settings(DEV_VIEWER_LOGIN="me").required_problems()[0]
    assert _settings(DEV_VIEWER_LOGIN="me", UNPACK_BASE_URL="http://localhost:8000").required_problems() == []
    assert _settings(DEV_VIEWER_LOGIN="me", UNPACK_BASE_URL="http://localhost.evil.com").required_problems()
    no_app = {"GITHUB_CLIENT_ID": "", "GITHUB_CLIENT_SECRET": ""}
    assert "SETUP_CODE" in _settings(**no_app).required_problems()[0] and "20" in _settings(**no_app, SETUP_CODE="short").required_problems()[0]
    assert _settings(**no_app, SETUP_CODE="x" * 20).required_problems() == []


@pytest.mark.parametrize("login", ["ana", "ben"])
async def test_last_admin_and_leaving(ana, ben, login) -> None:
    team = await make_team("Shop", ana, ben)
    who = {"ana": ana, "ben": ben}[login]
    res = await who.web.delete(f"/api/teams/{team}/members/{login}")
    assert res.status_code == (409 if login == "ana" else 204)
