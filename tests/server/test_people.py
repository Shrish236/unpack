"""Signing in with GitHub, and teams: who may do what, and what happens to the sessions."""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from server.app import services
from server.app.config import settings
from server.app.errors import ApiError
from server.app.routers.auth import safe_next

from .conftest import make_team
from .payload import clean, send, upload


@pytest.fixture
def account(monkeypatch):
    """The GitHub account that signs in. A test may change it, or make GitHub answer with an error."""
    who = {"id": 900, "login": "Zoe", "avatar_url": "https://a.test/z.png", "code": 200, "token": {"access_token": "gh"}, "user": 200}

    def _handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_token"):
            return httpx.Response(who["code"], json=who["token"])
        return httpx.Response(who["user"], json={k: who[k] for k in ("id", "login", "avatar_url")})
    monkeypatch.setattr(settings, "GITHUB_CLIENT_ID", "cid")
    monkeypatch.setattr(settings, "GITHUB_CLIENT_SECRET", "sec")
    services.set_transport(httpx.MockTransport(_handle))
    yield who
    services.set_transport(None)


async def _sign_in(web: httpx.AsyncClient, after: str = "/repos/1") -> httpx.Response:
    go = await web.get("/auth/login", params={"next": after})
    assert go.status_code == 302 and go.headers["location"].startswith("https://github.com/login/oauth/authorize?")
    state = parse_qs(urlsplit(go.headers["location"]).query)["state"][0]
    return await web.get("/auth/callback", params={"code": "c", "state": state})


async def test_first_visit_makes_an_account_and_the_next_one_finds_it(anon, account) -> None:
    back = await _sign_in(anon)
    assert back.status_code == 302 and back.headers["location"] == "/repos/1"
    cookie = next(c for c in back.headers.get_list("set-cookie") if "web_" in c).lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
    me = (await anon.get("/api/me")).json()
    assert me["login"] == "Zoe" and [t["personal"] for t in me["teams"]] == [True]
    account["login"] = "zoe-new"
    await _sign_in(anon)
    again = (await anon.get("/api/me")).json()
    assert again["login"] == "zoe-new" and again["teams"][0]["id"] == me["teams"][0]["id"]
    assert (await anon.post("/auth/logout", headers={"X-Unpack": ""})).status_code == 403
    old = dict(anon.cookies)
    assert (await anon.post("/auth/logout")).status_code == 204
    anon.cookies.update(old)
    assert (await anon.get("/api/me")).status_code == 401, "a copied cookie is worth nothing after signing out"


@pytest.mark.parametrize("change", [{"code": 500}, {"token": {"error": "bad_verification_code"}}, {"user": 401}])
async def test_sign_in_that_github_does_not_confirm(anon, account, change) -> None:
    account |= change
    res = await _sign_in(anon)
    assert res.status_code == 400 and "did not work" in res.text and (await anon.get("/api/me")).status_code == 401


async def test_a_sign_in_can_not_be_forged_or_repeated(anon, account) -> None:
    for params in ({}, {"code": "c"}, {"code": "c", "state": "x.y.z"}):
        assert (await anon.get("/auth/callback", params=params)).status_code == 400
    go = await anon.get("/auth/login")
    state = parse_qs(urlsplit(go.headers["location"]).query)["state"][0]
    mine = dict(anon.cookies)
    anon.cookies.clear()
    assert (await anon.get("/auth/callback", params={"code": "c", "state": state})).status_code == 400, "another browser"
    anon.cookies.update(mine)
    assert (await anon.get("/auth/callback", params={"code": "c", "state": state})).status_code == 302
    anon.cookies.update(mine)
    assert (await anon.get("/auth/callback", params={"code": "c", "state": state})).status_code == 400, "used up"


def test_after_sign_in_nobody_is_sent_to_another_site() -> None:
    assert (safe_next(None), safe_next("/a?b=c")) == ("/", "/a?b=c")
    for bad in ("//evil.test", "/\\evil.test", "https://evil.test", "/\t/evil.test", "javascript:x"):
        with pytest.raises(ApiError):
            safe_next(bad)


# teams


async def test_life_of_a_team(ana, ben, eve) -> None:
    tid = (await ana.web.post("/api/teams", json={"name": "  Shop  "})).json()["id"]
    assert (await ana.web.post("/api/teams", json={"name": "   "})).status_code == 400
    code = (await ana.web.post(f"/api/teams/{tid}/invites", json={})).json()["code"]
    for _ in range(2):  # joining twice changes nothing
        assert (await ben.web.post("/api/join", json={"code": f" {code} "})).json() == {"id": tid, "name": "Shop"}
    seen = (await ana.web.get(f"/api/teams/{tid}")).json()
    assert [(m["login"], m["role"]) for m in seen["members"]] == [("ana", "admin"), ("ben", "member")] and seen["invites"][0]["uses"] == 1
    assert "invites" not in (await ben.web.get(f"/api/teams/{tid}")).json() and (await eve.web.get(f"/api/teams/{tid}")).status_code == 404
    # A member can change nothing, an admin can.
    assert (await ben.web.patch(f"/api/teams/{tid}", json={"name": "Mine"})).status_code == 403
    assert (await ben.web.delete(f"/api/teams/{tid}/members/ana")).status_code == 403
    assert (await ana.web.patch(f"/api/teams/{tid}", json={"name": "Shops", "repo_owners": [" acme ", "acme", ""], "session_days": 30})).json() == {"ok": True}
    now = (await ana.web.get(f"/api/teams/{tid}")).json()
    assert (now["name"], now["settings"]["repo_owners"], now["settings"]["session_days"]) == ("Shops", ["acme"], 30)
    res = await ana.web.patch(f"/api/teams/{tid}", json={"session_days": 60, "result_days": 30})
    assert res.json()["error"]["code"] == "invalid_retention"
    assert (await ana.web.get(f"/api/teams/{tid}")).json()["settings"]["session_days"] == 30, "nothing of a refused change stays"
    assert (await ana.web.patch(f"/api/teams/{tid}/members/BEN", json={"role": "admin"})).json() == {"ok": True}
    assert (await ana.web.patch(f"/api/teams/{tid}/members/nobody", json={"role": "admin"})).status_code == 404
    assert (await ben.web.patch(f"/api/teams/{tid}/members/ana", json={"role": "member"})).json() == {"ok": True}
    assert (await ben.web.patch(f"/api/teams/{tid}/members/ben", json={"role": "member"})).json()["error"]["code"] == "last_admin"
    actions = [row["action"] for row in (await ben.web.get(f"/api/teams/{tid}/log")).json()]
    assert {"team_created", "invite_created", "member_joined", "team_settings_changed", "role_changed"} <= set(actions)
    assert (await ben.web.delete(f"/api/teams/{tid}", params={"confirm": "shops"})).status_code == 400
    assert (await ben.web.delete(f"/api/teams/{tid}", params={"confirm": "Shops"})).status_code == 204
    assert (await ben.web.get(f"/api/teams/{tid}")).status_code == 404


async def test_sessions_leave_a_team_with_their_person(ana, ben) -> None:
    tid = await make_team("Shop", ana, ben)
    for who, sid in ((ana, "sess_a"), (ben, "sess_b")):
        assert (await send(await who.laptop(tid), upload(clean(), sid=sid), sid)).status_code == 200
    [repo] = (await ana.web.get("/api/repos")).json()
    assert repo["sessions_30d"] == 2
    assert (await ben.web.delete(f"/api/teams/{tid}/members/ben")).status_code == 204
    assert (await ana.web.get("/api/repos")).json()[0]["sessions_30d"] == 1 and (await ben.web.get("/api/sessions")).json()["sessions"] == []
    assert (await ana.web.delete(f"/api/teams/{tid}/repos/none")).status_code == 404
    assert (await ana.web.delete(f"/api/teams/{tid}/repos/{repo['id']}")).status_code == 204
    assert (await ana.web.get("/api/repos")).json() == [] and (await ana.web.get("/api/sessions")).json()["sessions"] == []


async def test_a_personal_space_stays_personal(ana) -> None:
    tid = (await ana.web.get("/api/me")).json()["teams"][0]["id"]
    name = (await ana.web.get(f"/api/teams/{tid}")).json()["name"]
    for res in (await ana.web.post(f"/api/teams/{tid}/invites", json={}), await ana.web.delete(f"/api/teams/{tid}", params={"confirm": name}),
                await ana.web.delete(f"/api/teams/{tid}/members/ana")):
        assert res.status_code == 400 and res.json()["error"]["code"] == "personal_space"


async def test_choosing_where_a_machine_sends_to(ana, ben) -> None:
    await ana.laptop()
    [device] = (await ana.web.get("/api/devices")).json()
    mine, other = await make_team("Shop", ana), await make_team("Other", ben)
    path = f"/api/devices/{device['id']}"
    assert (await ana.web.patch(path, json={"team": mine})).json() == {"ok": True}
    assert (await ana.web.get("/api/devices")).json()[0]["team"]["id"] == mine
    assert (await ana.web.patch(path, json={"team": other})).status_code == 404 and (await ben.web.patch(path, json={"team": other})).status_code == 404
    assert (await ana.web.patch(path, json={"team": None})).json() == {"ok": True}


async def test_choices_of_a_person_reach_the_laptop(ana) -> None:
    laptop = await ana.laptop()
    assert (await laptop.get("/api/v1/cli/config")).json()["daily_credits"] == settings.DAILY_CREDITS
    await ana.web.patch("/api/me/settings", json={"ai_enabled": False, "daily_credits": 0, "metadata_only": True, "excluded_repos": [" a/b ", "", "a/b"]})
    got = (await laptop.get("/api/v1/cli/config")).json()
    assert (got["ai"], got["daily_credits"], got["metadata_only"], got["excluded_repos"]) == (False, 0, True, ["a/b"])
    assert (await ana.web.patch("/api/me/settings", json={"daily_credits": -1})).status_code == 400


async def test_the_list_of_sessions_can_be_filtered(ana) -> None:
    from .payload import rule_break

    laptop = await ana.laptop()
    for i, (log, repo) in enumerate(((clean("2026-12-01T10:00:00Z"), "shop"), (rule_break("2026-12-02T10:00:00Z"), "shop"), (clean("2026-12-03T10:00:00Z"), "bank"))):
        await send(laptop, upload(log, sid=f"sess_{i}", repo=repo), f"sess_{i}")

    async def _days(**params) -> list[str]:
        return [s["started_at"][8:10] for s in (await ana.web.get("/api/sessions", params=params)).json()["sessions"]]
    first = (await ana.web.get("/api/sessions", params={"limit": 2})).json()
    assert len(first["sessions"]) == 2 and first["more"] is True
    shop = next(r["id"] for r in first["repos"] if r["name"] == "acme/shop")
    assert await _days() == ["03", "02", "01"] and await _days(repo=shop) == ["02", "01"] and await _days(problems=True) == ["02"]
    assert await _days(after="2026-12-02T00:00:00Z") == ["03", "02"] and await _days(before="2026-12-02T00:00:00Z") == ["01"]
    assert await _days(outcome="verified") == [] and (await ana.web.get("/api/sessions", params={"outcome": "great"})).status_code == 400
    whole = (await ana.web.get("/api/me/export")).json()
    assert whole["login"] == "ana" and len(whole["sessions"]) == 3 and "timeline" not in whole["sessions"][0]
    assert [[f["type"] for f in s["findings"]] for s in whole["sessions"]] == [[], ["rule_broken"], []] and whole["sessions"][1]["findings"][0]["marked_wrong"] is False
