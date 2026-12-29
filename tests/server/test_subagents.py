"""Subagents are part of the session that started them: on the page, in the list and in every count."""

from __future__ import annotations

import json

from server.app.analysis.group import group_repo
from server.app.config import settings
from server.app.db import session_scope
from tests.kiro_log import Log
from unpack_core.kiro_atif import convert_kiro_session

from .payload import days_ago, rule_break, send, upload

BOSS, ONE, TWO = "sess_boss", "sess_one", "sess_two"


def boss(*kids: str) -> Log:
    """A session whose subagents worked in the background, in the shape that Kiro 3.14 writes."""
    log = Log(BOSS)
    log.meta["createdAt"] = days_ago(3)
    log.user("Fix both functions")
    for sid in kids:
        log.tool("invoke_sub_agent", {"name": "fixer", "prompt": f"The task of {sid}"}, "It is running in the background")
        call = log.records[-1]["payload"]["toolCallId"]
        log.rec("session_metadata", key="job", value={"event": "started", "jobId": sid, "details": {"kind": "subagent", "agentName": "fixer"}, "cardToolCallId": f"invoke_subagent_{call}"})
    log.say("Both are running.").end()
    for sid in kids:
        log.rec("session_metadata", key="job", value={"event": "ended", "jobId": sid, "status": "completed", "details": {"kind": "subagent"}, "result": f"{sid} is done"})
    return log.say("Done.").end()


def kid(sid: str) -> Log:
    log = rule_break()
    log.meta |= {"parentSessionId": BOSS, "createdReason": "subagent",
                 "_meta": {"kiro": {"serverSession": {"role": "subagent", "ownerSessionId": BOSS, "agentId": "fixer"}}}}
    return log


async def _regroup(web) -> dict:
    async with session_scope() as db:
        await group_repo(db, 1)
    return (await web.get(f"/api/repos/{(await web.get('/api/repos')).json()[0]['id']}")).json()


async def _all(laptop, order: tuple[str, ...]) -> None:
    for sid in order:
        r = await send(laptop, upload(boss(ONE, TWO) if sid == BOSS else kid(sid), sid=sid), sid)
        assert r.status_code == 200, r.text


async def test_a_session_holds_its_subagents(ana) -> None:
    web, laptop = ana.web, await ana.laptop()
    for order in ((ONE, BOSS, TWO), (BOSS, ONE, TWO)):  # whichever is sent first
        await _all(laptop, order)
        [row] = (await web.get("/api/sessions")).json()["sessions"]
        assert (row["subagent_count"], row["problems"]) == (2, 2)
    d = (await web.get(f"/api/sessions/{row['id']}")).json()
    assert [(s["name"], s["task"], s["result"], s["problems"], s["went_well"], s["events"]) for s in d["subagents"]] == [
        ("fixer", "The task of sess_one", "sess_one is done", 1, True, []), ("fixer", "The task of sess_two", "sess_two is done", 1, True, [])]
    assert d["subagents"][0]["titles"] and d["problems"] == 0
    one = (await web.get(f"/api/sessions/{d['subagents'][0]['id']}")).json()
    assert one["same_run"]["parent"]["id"] == row["id"] and one["problems"] == 1 and one["subagents"] == []
    assert len((await web.get("/api/sessions?problems=true")).json()["sessions"]) == 1  # its subagents had them
    repo = (await web.get("/api/repos")).json()[0]
    assert repo["sessions_30d"] == 1 and len((await web.get(f"/api/sessions?repo={repo['id']}")).json()["sessions"]) == 1
    page = (await web.get(f"/api/repos/{repo['id']}")).json()
    assert (page["checked"], page["last_30_days"]["sessions"], page["guidance"]["sessions"]) == (1, 1, 1)
    rules = page["guidance"]["files"][0] if page["guidance"]["files"][0]["path"].endswith("rules.md") else page["guidance"]["files"][1]
    assert (rules["available"], rules["loaded"], rules["broken"]) == (1, 1, 2)
    assert (await web.delete(f"/api/sessions/{row['id']}")).status_code == 204
    assert (await web.get("/api/sessions")).json()["sessions"] == [] and (await web.get(f"/api/sessions/{one['id']}")).status_code == 404


async def test_subagents_are_not_several_sessions_of_a_problem(ana, monkeypatch) -> None:
    """Three subagents of one session that break a rule are one session with the problem, not three."""
    web, laptop = ana.web, await ana.laptop()
    monkeypatch.setattr(settings, "ISSUE_MIN_SESSIONS", 2)
    monkeypatch.setattr(settings, "ISSUE_MIN_SESSIONS_COSTLY", 2)
    await _all(laptop, (BOSS, ONE, TWO))
    assert (await _regroup(web))["issues"] == []
    await send(laptop, upload(rule_break(), sid="sess_other"), "sess_other")
    [issue] = (await _regroup(web))["issues"]
    assert issue["sessions"] == 2 and issue["detail"]["of"] == 2
    full = (await web.get(f"/api/issues/{issue['id']}")).json()
    assert len(full["evidence"]) == 2 and full["causes"] == [{"cause": "not_reviewed", "sessions": 2}]


async def test_a_subagent_alone_is_shown(ana) -> None:
    """The session that started it may not be there, for example because its repository is left out."""
    web, laptop = ana.web, await ana.laptop()
    await send(laptop, upload(kid(ONE), sid=ONE), ONE)
    [row] = (await web.get("/api/sessions")).json()["sessions"]
    assert row["run"]["kind"] == "subagent" and row["problems"] == 1


async def test_steps_that_are_kept_inside(ana) -> None:
    web, laptop = ana.web, await ana.laptop()
    log = boss()
    log.user("Now the other").rec("sub_agent_start", subSessionId="s-1", subAgentName="reader", prompt="Read a.py").rec(
        "sub_agent_complete", subSessionId="s-1", response="It failed", status="error").say("Done.").end()
    body = upload(log, sid=BOSS)
    inside = [json.dumps({"id": "x1", "timestamp": "2026-12-01T10:00:01.000Z", "payload": {"type": "tool_call", "toolCallId": "c", "toolName": "read_file", "args": {"path": "a.py"}, "executionId": "s-1"}})]
    body["session"] = convert_kiro_session(session_meta=log.meta, lines=log.lines, sub_executions={"s-1": inside})
    await send(laptop, body, BOSS)
    [row] = (await web.get("/api/sessions")).json()["sessions"]
    [s] = (await web.get(f"/api/sessions/{row['id']}")).json()["subagents"]
    assert (s["id"], s["name"], s["task"], s["result"], s["went_well"], [e["path"] for e in s["events"]]) == (None, "reader", "Read a.py", "It failed", False, ["a.py"])
