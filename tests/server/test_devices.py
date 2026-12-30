from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select, update

from server.app.db import session_scope
from server.app.deps import now
from server.app.models import Device, DeviceCode, RefreshToken

from .conftest import make_team


async def _start(anon, **kw):
    res = await anon.post("/api/v1/device/code", json={"device_name": "mac", "os": "Darwin 25"} | kw)
    assert res.status_code == 200, res.text
    return res.json()


async def _poll(anon, code):
    return await anon.post("/api/v1/device/token", json={"device_code": code["device_code"]})


async def _signed_in(anon, person):
    code = await _start(anon)
    assert (await person.web.post(f"/api/device-requests/{code['user_code']}", json={"approve": True})).json() == {"approved": True}
    return (await _poll(anon, code)).json()


async def test_sign_in_and_single_use(anon, ana) -> None:
    code = await _start(anon)
    assert (await _poll(anon, code)).json()["error"]["code"] == "authorization_pending"
    assert (await _poll(anon, code)).json()["error"]["code"] == "slow_down"
    seen = (await ana.web.get(f"/api/device-requests/{code['user_code'].lower().replace('-', ' ')}")).json()
    assert seen["device_name"] == "mac" and seen["invited_to"] is None
    await ana.web.post(f"/api/device-requests/{code['user_code']}", json={"approve": True})
    tokens = (await _poll(anon, code)).json()
    assert tokens["expires_in"] == 3600
    assert (await _poll(anon, code)).json()["error"]["code"] == "expired_token"  # works once
    assert (await ana.web.get(f"/api/device-requests/{code['user_code']}")).status_code == 404
    head = {"Authorization": f"Bearer {tokens['access_token']}"}
    assert (await anon.get("/api/v1/cli/config", headers=head)).json()["user"] == "ana"
    async with session_scope() as db:
        stored = [r.token_hash for r in (await db.execute(select(RefreshToken))).scalars()]
        device = (await db.execute(select(Device))).scalar_one()
    assert tokens["refresh_token"] not in stored and tokens["access_token"] != device.access_hash


async def test_denied_expired_and_wrong_codes(anon, ana) -> None:
    code = await _start(anon)
    await ana.web.post(f"/api/device-requests/{code['user_code']}", json={"approve": False})
    assert (await _poll(anon, code)).json()["error"]["code"] == "access_denied"
    code = await _start(anon)
    async with session_scope() as db:
        await db.execute(update(DeviceCode).values(expires_at=now() - timedelta(seconds=1)))
    assert (await _poll(anon, code)).json()["error"]["code"] == "expired_token"
    assert (await ana.web.post(f"/api/device-requests/{code['user_code']}", json={"approve": True})).status_code == 404
    guesses = [(await ana.web.get("/api/device-requests/BBBBBBBB")).status_code for _ in range(25)]
    assert guesses[0] == 404 and guesses[-1] == 429


async def test_refresh_lost_reply_and_reuse(anon, ana) -> None:
    first = await _signed_in(anon, ana)

    async def _refresh(token):
        return await anon.post("/api/v1/token/refresh", json={"refresh_token": token})

    second = (await _refresh(first["refresh_token"])).json()
    again = await _refresh(first["refresh_token"])  # the reply was lost, so the laptop asks again
    assert again.status_code == 200
    for t in (second, again.json()):
        assert (await anon.get("/api/v1/cli/config", headers={"Authorization": f"Bearer {t['access_token']}"})).status_code == 200
    async with session_scope() as db:
        await db.execute(update(RefreshToken).where(RefreshToken.used_at.is_not(None)).values(used_at=now() - timedelta(minutes=5)))
    assert (await _refresh(first["refresh_token"])).json()["error"]["code"] == "invalid_grant"
    # Someone holds a copy, so the whole sign-in ends.
    assert (await _refresh(second["refresh_token"])).status_code == 400
    head = {"Authorization": f"Bearer {again.json()['access_token']}"}
    assert (await anon.get("/api/v1/cli/config", headers=head)).status_code == 401


async def test_expired_access_and_removed_device(anon, ana) -> None:
    tokens = await _signed_in(anon, ana)
    head = {"Authorization": f"Bearer {tokens['access_token']}"}
    async with session_scope() as db:
        await db.execute(update(Device).values(access_expires_at=now() - timedelta(seconds=1)))
    assert (await anon.get("/api/v1/cli/config", headers=head)).status_code == 401
    tokens = (await anon.post("/api/v1/token/refresh", json={"refresh_token": tokens["refresh_token"]})).json()
    device = (await ana.web.get("/api/devices")).json()[0]
    assert (await ana.web.delete(f"/api/devices/{device['id']}")).status_code == 204
    head = {"Authorization": f"Bearer {tokens['access_token']}"}
    assert (await anon.put("/api/v1/sessions/sess_x", json={}, headers=head)).status_code == 401
    assert (await anon.post("/api/v1/token/refresh", json={"refresh_token": tokens["refresh_token"]})).status_code == 400


async def test_credits_used_are_shown_to_the_owner(anon, ana) -> None:
    tokens = await _signed_in(anon, ana)
    head = {"Authorization": f"Bearer {tokens['access_token']}"}

    async def _shown():
        return (await ana.web.get("/api/devices")).json()[0]["credits"]

    assert await _shown() is None, "a machine that never said is unknown, not zero"
    for days in ({"2026-12-01": 1.5}, {"2026-12-01": 2, "2026-12-02": 0.25}):
        assert (await anon.post("/api/v1/credits", json={"days": days}, headers=head)).status_code == 204
        assert await _shown() == days
    for bad in ({"soon": 1}, {"2026-12-01": -1}, {f"2026-01-{n:02}": 1 for n in range(1, 32)} | {"2026-02-01": 1}):
        assert (await anon.post("/api/v1/credits", json={"days": bad}, headers=head)).status_code == 400
    assert await _shown() == days


async def test_invite_joins_the_team(anon, ana, ben, eve) -> None:
    team = await make_team("Shop", ana)
    made = (await ana.web.post(f"/api/teams/{team}/invites", json={"days": 1})).json()
    assert made["code"] in made["install"]
    code = await _start(anon, invite=made["code"])
    assert (await ben.web.get(f"/api/device-requests/{code['user_code']}")).json()["invited_to"]["id"] == team
    await ben.web.post(f"/api/device-requests/{code['user_code']}", json={"approve": True, "team": team})
    tokens = (await _poll(anon, code)).json()
    conf = (await anon.get("/api/v1/cli/config", headers={"Authorization": f"Bearer {tokens['access_token']}"})).json()
    assert conf["team"] == "Shop"
    assert (await ben.web.get(f"/api/teams/{team}")).json()["role"] == "member"
    # Without the invite, naming the team is not enough.
    plain = await _start(anon)
    assert (await eve.web.post(f"/api/device-requests/{plain['user_code']}", json={"approve": True, "team": team})).status_code == 404
    await ana.web.delete(f"/api/teams/{team}/invites/{made['id']}")
    assert (await anon.post("/api/v1/device/code", json={"device_name": "x", "invite": made["code"]})).status_code == 400
    assert (await eve.web.post("/api/join", json={"code": made["code"]})).status_code == 404
