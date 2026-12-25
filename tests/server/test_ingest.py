from __future__ import annotations

import gzip
import json
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select, text, update

from server.app.analysis.group import group_repo
from server.app.analysis.retention import retention_job
from server.app.config import settings
from server.app.db import session_scope
from server.app.deps import now
from server.app.models import Session, SessionFinding
from tests.kiro_log import SNAPSHOT, Log

from .conftest import make_team
from .payload import clean, days_ago, rule_break, send, upload


def _files() -> list[Path]:
    return [p for p in Path(settings.DATA_DIR).rglob("*") if p.is_file()]


async def test_upload_repeat_and_out_of_order(ana) -> None:
    laptop = await ana.laptop()
    body = upload(rule_break())
    first = await send(laptop, body)
    assert first.status_code == 200 and first.json()["changed"]
    assert not (await send(laptop, body)).json()["changed"]
    later = upload(clean())
    assert (await send(laptop, later)).json() == first.json()
    assert not (await send(laptop, body)).json()["changed"]  # an old upload arrives last
    rows = (await ana.web.get("/api/sessions")).json()["sessions"]
    assert len(rows) == 1 and rows[0]["problems"] == 0 and rows[0]["repo"]["name"] == "acme/shop"
    assert len(_files()) == 1
    detail = (await ana.web.get(f"/api/sessions/{rows[0]['id']}")).json()
    assert detail["timeline"]["events"][0]["kind"] == "user"
    assert detail["guidance"][0]["loaded"]


async def test_ai_results_can_arrive_later(ana) -> None:
    laptop = await ana.laptop()
    body = upload(rule_break(), ai="waiting")
    await send(laptop, body)
    body["findings"][0] |= {"verdict": "justified", "verdict_reason": "The person asked for it."}
    await send(laptop, body | {"ai": "done", "revision": body["revision"] + 1})
    row = (await ana.web.get("/api/sessions")).json()["sessions"][0]
    assert row["ai"] == "done" and row["problems"] == 0


async def test_bad_uploads_are_refused(ana, monkeypatch) -> None:
    laptop = await ana.laptop()
    good = upload(rule_break())

    async def _code(body) -> tuple[int, str]:
        res = await send(laptop, body)
        assert "pytest" not in res.text  # an error never repeats the content
        return res.status_code, res.json()["error"]["code"]

    assert await _code(good | {"session": "hello"}) == (422, "unsupported_format")
    assert await _code(good | {"session": good["session"].replace("ATIF-v2.0", "ATIF-v9")}) == (422, "unsupported_format")
    broken = good["session"].replace('"step_id": 2,', '"step_id": 1,', 1)
    assert await _code(good | {"session": broken}) == (422, "invalid_session")
    timeless = good["session"].replace("2026-12-01T10:00:01.000Z", "private words", 9)
    res = await send(laptop, good | {"session": timeless})
    assert "start_time" in res.text and "private" not in res.text
    finding = good["findings"][0] | {"steps": [999]}
    assert await _code(good | {"findings": [finding]}) == (422, "unknown_event")
    assert await _code(good | {"findings": good["findings"] * 2}) == (422, "duplicate_result")
    assert await _code(good | {"format": 99}) == (426, "cli_too_old")
    assert await _code(good | {"repo": {"owner": "../x", "name": "y"}}) == (422, "invalid_upload")
    old = await laptop.put("/api/v1/sessions/sess_test", json=good, headers={"User-Agent": "unpack-cli/0.1.0"})
    assert old.status_code == 426 and "update needed" in old.json()["error"]["message"]
    bomb = gzip.compress(b"[" + b" " * 3_000_000 + b"]")
    monkeypatch.setattr(settings, "MAX_PAYLOAD_UNCOMPRESSED_BYTES", 1_000_000)
    res = await laptop.put("/api/v1/sessions/sess_test", content=bomb, headers={"Content-Encoding": "gzip"})
    assert res.status_code == 413
    res = await laptop.put("/api/v1/sessions/sess_test", content=bomb[:50], headers={"Content-Encoding": "gzip"})
    assert res.status_code == 400
    assert _files() == []
    zipped = gzip.compress(json.dumps(good).encode())
    assert (await laptop.put("/api/v1/sessions/sess_test", content=zipped, headers={"Content-Encoding": "gzip"})).status_code == 200


async def test_the_token_decides_owner_and_team(ana, ben) -> None:
    await send(await ana.laptop(), upload(rule_break()))
    res = await send(await ben.laptop(), upload(clean()) | {"user": "ana", "team": 1})
    assert res.status_code == 200
    assert (await ana.web.get("/api/sessions")).json()["sessions"][0]["problems"] == 1
    assert (await ben.web.get("/api/sessions")).json()["sessions"][0]["problems"] == 0


async def test_a_team_takes_only_the_repos_it_wants(ana) -> None:
    team = await make_team("Shop", ana)
    await ana.web.patch(f"/api/teams/{team}", json={"repo_owners": ["acme"]})
    laptop = await ana.laptop(team)
    await send(laptop, upload(clean(), sid="sess_a"), "sess_a")
    await send(laptop, upload(clean(), sid="sess_b", owner="ana", repo="diary"), "sess_b")
    teams = {s["repo"]["name"]: s["team"]["name"] for s in (await ana.web.get("/api/sessions")).json()["sessions"]}
    assert teams == {"acme/shop": "Shop", "ana/diary": "ana"}


async def test_text_is_encrypted_and_scrubbed(ana, caplog) -> None:
    key = "AKIA" + "Z7Q2M4X9P1L8K3J5"
    log = clean()
    log.user(f"Use {key} please, bananas").say("ok").end()
    await send(await ana.laptop(), upload(log))
    raw = b"".join(p.read_bytes() for p in _files())
    assert b"bananas" not in raw and key.encode() not in raw
    async with session_scope() as db:
        dump = str([dict(r._mapping) for r in await db.execute(text("SELECT * FROM sessions"))])
        dump += str([dict(r._mapping) for r in await db.execute(text("SELECT * FROM findings"))])
    assert "bananas" not in dump and "Check the tests" not in dump
    sid = (await ana.web.get("/api/sessions")).json()["sessions"][0]["id"]
    page = (await ana.web.get(f"/api/sessions/{sid}")).text
    assert "bananas" in page and key not in page
    assert "bananas" not in caplog.text


async def test_deleting_removes_file_rows_and_counts(ana, ben) -> None:
    team = await make_team("Shop", ana, ben)
    for person, n in ((ana, 2), (ben, 1)):
        laptop = await person.laptop(team)
        for i in range(n):
            await send(laptop, upload(rule_break(), sid=f"sess_{person.login}{i}"), f"sess_{person.login}{i}")
    async with session_scope() as db:
        await group_repo(db, 1)
    repo = (await ana.web.get("/api/repos")).json()[0]
    assert repo["issues"] == 1
    sid = (await ben.web.get("/api/sessions")).json()["sessions"][0]["id"]
    assert (await ben.web.delete(f"/api/sessions/{sid}")).status_code == 204
    async with session_scope() as db:
        await group_repo(db, 1)
        assert (await db.execute(select(func.count()).select_from(SessionFinding))).scalar_one() == 2
    assert len(_files()) == 2 and (await ana.web.get("/api/repos")).json()[0]["issues"] == 0
    assert (await ana.web.delete(f"/api/teams/{team}?confirm=Shop")).status_code == 204
    assert _files() == [] and (await ana.web.get("/api/sessions")).json()["sessions"] == []


async def test_deleting_an_account(ana, ben) -> None:
    team = await make_team("Shop", ana, ben)
    await send(await ana.laptop(team), upload(clean()))
    assert (await ana.web.delete("/api/me?confirm=ana")).status_code == 409  # the team would have no admin
    await ana.web.patch(f"/api/teams/{team}/members/ben", json={"role": "admin"})
    assert (await ana.web.delete("/api/me?confirm=ana")).status_code == 204
    assert _files() == [] and (await ana.web.get("/api/me")).status_code == 401
    assert (await ben.web.get(f"/api/teams/{team}")).status_code == 200


async def test_retention_keeps_results_then_removes_them(ana) -> None:
    await send(await ana.laptop(), upload(rule_break()))

    async def _age(days: int) -> None:
        async with session_scope() as db:
            await db.execute(update(Session).values(updated_at=now() - timedelta(days=days)))
        await retention_job({})

    await _age(80)
    assert len(_files()) == 1
    await _age(100)
    assert _files() == []
    row = (await ana.web.get("/api/sessions")).json()["sessions"][0]
    detail = (await ana.web.get(f"/api/sessions/{row['id']}")).json()
    assert detail["timeline"] is None and detail["findings"] and row["problems"] == 1
    await _age(400)
    assert (await ana.web.get("/api/sessions")).json()["sessions"] == []


async def test_checks_can_run_again_on_the_server(ana) -> None:
    from server.app.jobs.handlers import dispatch

    body = upload(rule_break())
    lost = body["findings"]
    await send(await ana.laptop(), body | {"findings": []})
    await dispatch("recheck", {"session_id": 1})
    row = (await ana.web.get("/api/sessions")).json()["sessions"][0]
    detail = (await ana.web.get(f"/api/sessions/{row['id']}")).json()
    assert [f["type"] for f in detail["findings"]] == [f["type"] for f in lost]


@pytest.mark.parametrize("verdict", ["justified", "not_reviewed"])
async def test_checking_again_keeps_what_the_ai_said(ana, verdict) -> None:
    from server.app.jobs.handlers import dispatch

    said = {"verdict": verdict, "verdict_reason": "There was no other way."}
    by_ai = {"type": "shortcut", "check": "shortcut", "check_version": 1, "title": "A check was switched off", "steps": [2], "turn": 1, "confidence": "ai_review", "verdict": "real_problem"}
    body = upload(rule_break())
    [rule] = [f for f in body["findings"] if f["type"] == "rule_broken"]
    sent = await send(await ana.laptop(), body | {"findings": [rule | said, by_ai]})
    await dispatch("recheck", {"session_id": 1})
    detail = (await ana.web.get(f"/api/sessions/{sent.json()['id']}")).json()
    assert {(f["type"], f["verdict"], f["verdict_reason"]) for f in detail["findings"]} == {
        ("rule_broken", verdict, "There was no other way."), ("shortcut", "real_problem", "")}


async def test_a_better_check_reaches_old_sessions_by_itself(ana, monkeypatch) -> None:
    from sqlalchemy import text

    from server.app.db import session_scope
    from server.app.jobs.handlers import dispatch
    from unpack_core import checks

    async def _waiting() -> int:
        async with session_scope() as db:
            return (await db.execute(text("SELECT count(*) FROM jobs WHERE type = 'recheck' AND status = 'queued'"))).scalar_one()

    await send(await ana.laptop(), upload(rule_break()))
    await dispatch("retention", {})
    assert await _waiting() == 0
    version, fn = checks.CHECKS["mcp_failing"]
    monkeypatch.setitem(checks.CHECKS, "mcp_failing", (version + 1, fn))
    await dispatch("retention", {})
    assert await _waiting() == 1
    await dispatch("recheck", {"session_id": 1})
    async with session_scope() as db:
        await db.execute(text("DELETE FROM jobs"))
    await dispatch("retention", {})
    assert await _waiting() == 0


async def test_all_models_of_a_session_are_shown(ana) -> None:
    log = Log().model("opus").user("Plan it").say("A plan.").end().model("sonnet").user("Build it").say("Built.").end()
    assert (await send(await ana.laptop(), upload(log))).status_code == 200
    row = (await ana.web.get("/api/sessions")).json()["sessions"][0]
    d = (await ana.web.get(f"/api/sessions/{row['id']}")).json()
    assert row["model"] == d["model"] == "opus, sonnet" and [t["model"] for t in d["timeline"]["turns"]] == ["opus", "sonnet"]


async def test_session_page_shows_skills_tools_and_where_it_began(ana) -> None:
    log = Log().user("Fix the stock").steering()
    log.meta["createdAt"] = days_ago(3)
    for out, ok in (("error: timeout", False), ("3", True)):
        log.tool("tool_call", {"tool_id": "tool::stock::get"}, out, ok)
    sha = "0123456789abcdef0123456789abcdef01234567"
    snap = SNAPSHOT | {"mcp_servers": [{"name": "stock"}, {"name": "mail"}]}
    body = upload(log.say("Done.").end(), snapshot=snap, git={"commit": sha, "branch": "fix/stock"})
    assert (await send(await ana.laptop(), body)).status_code == 200
    row = (await ana.web.get("/api/sessions")).json()["sessions"][0]
    d = (await ana.web.get(f"/api/sessions/{row['id']}")).json()
    assert d["tools"] == [{"name": "mail", "calls": 0, "failed": 0}, {"name": "stock", "calls": 2, "failed": 1}]
    assert d["timeline"]["start"] == {"branch": "fix/stock", "commit": sha}
    assert [s["state"] for s in d["timeline"]["skills"]] == ["not_loaded"]
    repo = (await ana.web.get(f"/api/repos/{row['repo']['id']}")).json()
    assert repo["tools"][0] == {"name": "stock", "available": 1, "used": 1, "calls": 2, "failed": 1}
    file = next(f for f in repo["guidance"]["files"] if f["path"].endswith("rules.md"))
    assert file["size"] > 50 and file["rules"] == file["checked"] + len(file["unchecked"]) and "Keep functions short and clear." in file["unchecked"]


async def test_marked_wrong_survives_and_stops_counting(ana) -> None:
    laptop = await ana.laptop()
    body = upload(rule_break())
    await send(laptop, body)
    sid = (await ana.web.get("/api/sessions")).json()["sessions"][0]["id"]
    fid = (await ana.web.get(f"/api/sessions/{sid}")).json()["findings"][0]["id"]
    await ana.web.patch(f"/api/sessions/{sid}/findings/{fid}", json={"wrong": True})
    await send(laptop, body | {"revision": body["revision"] + 5})
    detail = (await ana.web.get(f"/api/sessions/{sid}")).json()
    assert detail["findings"][0]["marked_wrong"] and detail["problems"] == 0


async def test_more_uploads_at_once_than_database_connections(ana) -> None:
    import asyncio

    laptop = await ana.laptop()
    body = upload(clean())
    res = await asyncio.wait_for(asyncio.gather(*(send(laptop, body, f"sess_{i}") for i in range(40))), 25)
    assert {r.status_code for r in res} == {200}


async def test_workflow_steps_are_linked_and_can_be_filtered(ana, ben) -> None:
    laptop = await ana.laptop()

    def _step(name: str):
        log = clean()
        log.meta["_meta"] = {"kiro": {"serverSession": {"role": "workflow-step", "ownerSessionId": "sess_start"},
                                      "workflow": {"workflowId": "wf_1", "workflowName": "nightly", "nodeId": name}}}
        return log

    start = clean()
    start.rec("user", source="steer", content='{"workflowId": "wf_1", "workflowName": "nightly"}',
              _meta={"kiro": {"notification": {"kind": "workflow-progress", "eventType": "run_start"}}})
    for sid, log in {"sess_start": start, "sess_fix": _step("fix"), "sess_test": _step("test"), "sess_other": clean()}.items():
        assert (await send(laptop, upload(log, sid=sid, git={"worktree": "w1"} if sid == "sess_fix" else None), sid)).status_code == 200
    # The same workflow id from someone else is not mixed in.
    await send(await ben.laptop(), upload(_step("fix"), sid="sess_ben"), "sess_ben")

    async def _list(by: str) -> list[str]:
        return sorted(s["run"]["step"] for s in (await ana.web.get(f"/api/sessions?started_by={by}")).json()["sessions"])

    assert await _list("program") == ["fix", "test"] and await _list("person") == ["", ""]
    rows = (await ana.web.get("/api/sessions?started_by=program")).json()["sessions"]
    fix = next(r for r in rows if r["run"]["step"] == "fix")
    assert {k: v for k, v in fix["run"].items() if v} == {"kind": "workflow_step", "workflow": "nightly", "step": "fix", "worktree": "w1"}
    detail = (await ana.web.get(f"/api/sessions/{fix['id']}")).json()
    assert [s["step"] for s in detail["same_run"]["steps"]] == ["fix", "test"]
    assert detail["timeline"]["events"][0]["by_program"]
    parent = (await ana.web.get(f"/api/sessions/{detail['same_run']['parent']['id']}")).json()
    assert parent["run"]["kind"] == "person" and [s["step"] for s in parent["same_run"]["steps"]] == ["fix", "test"]


async def test_an_emptied_folder_is_no_longer_a_repository(ana) -> None:
    laptop = await ana.laptop()
    await send(laptop, upload(clean(), owner="local", repo="fix-1"))
    await send(laptop, upload(clean()))
    assert [r["name"] for r in (await ana.web.get("/api/repos")).json()] == ["acme/shop"]


async def test_a_session_that_moves_changes_both_repositories(ana) -> None:
    """Otherwise the old one would go on counting problems of a session that it no longer has."""
    laptop = await ana.laptop()
    await send(laptop, upload(rule_break(), repo="old"))
    async with session_scope() as db:
        await db.execute(text("DELETE FROM jobs"))
    await send(laptop, upload(rule_break(), repo="new"))
    async with session_scope() as db:
        waiting = (await db.execute(text("SELECT payload->>'repo_id' FROM jobs WHERE type = 'group_repo'"))).scalars().all()
        assert len(set(waiting)) == 2
        await db.execute(text("DELETE FROM jobs"))
    await send(laptop, upload(clean(), repo="new"))
    async with session_scope() as db:
        assert (await db.execute(text("SELECT count(*) FROM jobs WHERE type = 'group_repo'"))).scalar_one() == 1


async def test_what_the_summary_says_about_who_ran_it_is_a_guess(ana) -> None:
    laptop = await ana.laptop()
    body = upload(clean())
    body["summary"] |= {"started_by": "program", "started_by_why": "One message that says everything."}
    await send(laptop, body)
    row = (await ana.web.get("/api/sessions?started_by=program")).json()["sessions"][0]
    assert row["run"]["kind"] == "likely_program"
