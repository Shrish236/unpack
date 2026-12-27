"""Kiro sessions to ATIF."""

from __future__ import annotations

import json

import atif
import pytest

from tests.kiro_log import ROOT, SKILL, SNAPSHOT, Log
from unpack_core.ai.claims import check_claim
from unpack_core.ai.summary import UNTESTED, code_summary
from unpack_core.kiro_atif import MAX_TEXT, convert_kiro_session, rfc3339
from unpack_core.schema import (
    EXT,
    UnsupportedFormat,
    load_session,
    problem_place,
    validation_errors,
)
from unpack_core.strip import without_text
from unpack_core.timeline import build_timeline


def _steps(text: str) -> list[dict]:
    return [json.loads(ln)["step"] for ln in text.splitlines() if '"type": "step"' in ln]


def _head(text: str) -> dict:
    return json.loads(text.splitlines()[1])["trajectory"]


def _full() -> Log:
    log = Log().user("fix it").steering().say("Looking.").read("src/a.py").edit("src/a.py", "a", "b")
    log.sh("make test", "1 failed", 2).deny("execute_bash", {"command": "rm -rf /"})
    log.tool("tool_call", {"tool_id": "tool::stock::get_stock", "arguments": {"product": "hat"}}, "12")
    log.tool("load_resource", {"id": "skill::add-discount"}, "1. Do it").tool("unknown_thing", {"x": 1})
    log.rec("session_metadata", key="displayError", value={"errorType": "throttled", "message": "slow down"})
    log.rec("tombstone", kind="summarization", metadata={"compaction": {"trigger": "manual", "tokensBefore": 900}})
    log.rec("assistant", content="Summary so far", operationType="Summary")
    log.rec("tombstone", kind="checkpoint_revert", effectiveFromMessageId="r3").say("Done.").rec("brand_new_event", a=1)
    return log.end()


def test_valid_and_in_time_order() -> None:
    text = _full().atif()
    assert validation_errors(text) == []
    assert [f for f in atif.validate_bytes(text)] == []
    steps = _steps(text)
    assert [s["step_id"] for s in steps] == list(range(1, len(steps) + 1))
    assert [s["start_time"] for s in steps] == sorted(s["start_time"] for s in steps)


def test_everything_is_kept() -> None:
    text = _full().atif()
    actions = {a["action_id"]: a for s in _steps(text) for a in s.get("actions", [])}
    assert len(actions) == 7
    kinds = [a.get("canonical", {}).get("type") for a in actions.values()]
    assert kinds == ["file_read", "file_write", "shell_command", "shell_command", None, "skill_activate", None]
    by_name = {a["name"]: a for a in actions.values()}
    assert by_name["get_stock"]["extensions"][EXT]["mcp_server"] == "stock"
    shells = [a for a in actions.values() if a["name"] == "execute_bash"]
    assert shells[0]["canonical"]["shell_command"]["exit_code"] == 2
    assert shells[1]["approval"] == {"decision": "rejected", "authority": "user", "reason": "Denied by user"}
    notes = [s["extensions"][EXT].get("kind") for s in _steps(text) if s["source"] == "system"]
    assert notes == ["guidance_loaded", "error_shown", "compaction", "rollback"]
    comp = next(s["compaction"] for s in _steps(text) if s.get("compaction"))
    assert comp == {"summary": "Summary so far", "trigger": "manual", "tokens_before": 900}
    ext = _head(text)["extensions"][EXT]
    assert ext["unknown_records"] == {"brand_new_event": 1}
    assert ext["turns"][0]["credits"] == 0.06


def test_growing_session_keeps_ids() -> None:
    log = _full()
    whole = _steps(log.atif())
    for cut in range(1, len(log.records)):
        part = Log()
        part.records = log.records[:cut]
        got = [(s["step_id"], s["event_ids"]) for s in _steps(part.atif())]
        assert got == [(s["step_id"], s["event_ids"]) for s in whole[: len(got)]]


def test_broken_and_repeated_lines() -> None:
    log = Log().user("hi").say("hello").end()
    lines = log.lines
    from unpack_core.kiro_atif import convert_kiro_session
    text = convert_kiro_session(session_meta=log.meta, lines=[*lines[:2], "{half a li", "[]", *lines[1:]])
    assert validation_errors(text) == []
    assert len(_steps(text)) == 2
    assert _head(text)["extensions"][EXT]["malformed_lines"] == 2


def test_long_output_is_cut_and_marked() -> None:
    big = "é" * (MAX_TEXT + 10)
    text = Log().user("hi").sh("cat big", big).end().atif()
    part = next(a for s in _steps(text) for a in s.get("actions", []))["output"][0]
    assert len(part["text"]) < MAX_TEXT + 100
    mark = part["modified_fields"]["text"]["truncation"]
    assert mark["original_bytes"] > 2 * MAX_TEXT
    assert validation_errors(text) == []


def test_denied_by_settings_is_not_a_person() -> None:
    text = Log().user("x").deny("execute_bash", {"command": "ls"}, "this non-interactive run does not allow this call.").end().atif()
    action = next(a for s in _steps(text) for a in s.get("actions", []))
    assert action["approval"]["authority"] == "policy"


def test_cancelled_call_is_not_a_denial() -> None:
    log = Log().user("x")
    log.rec("tool_call", toolCallId="c1", toolName="execute_bash", args={"command": "ls"})
    log.rec("interaction_resolved", toolCallId="run_command_c1", modelToolUseId="c1", outcome="cancelled")
    log.rec("tool_result", toolCallId="c1", content="cancelled before it was approved", success=False, status="denied")
    tl = log.end("cancelled").timeline()
    call = next(e for e in tl.events if e.kind == "shell")
    assert not call.denied
    assert not call.finished


def test_rewind_copies_are_marked() -> None:
    log = Log().user("first").say("a").end().user("second").say("b").end()
    log.meta |= {"parentSessionId": "sess_old", "createdAt": "2026-12-01T10:00:05.500Z"}
    tl = log.timeline()
    assert tl.copied_turns == {1}
    assert tl.users()[1].ext["after_rewind"] is True


def test_subagents_are_linked() -> None:
    log = Log().user("review").rec("sub_agent_start", subSessionId="s-1", subAgentName="reviewer")
    log.rec("sub_agent_complete", subSessionId="s-1", response="All fine").say("ok").end()
    child = Log().user("sub task").edit("src/a.py", "a", "b").end()
    text = log.atif(sub_executions={"s-1": child.lines})
    assert validation_errors(text) == []
    tl = log.timeline(sub_executions={"s-1": child.lines})
    assert tl.subagents == [{"id": "s-1", "name": "reviewer", "log_found": True, "edits": ["src/a.py"], "ran_tests": False, "result": "All fine"}]
    assert not log.timeline().subagents[0]["log_found"]


def test_unknown_version_is_refused() -> None:
    good = Log().user("hi").end().atif()
    assert load_session(good)
    for bad in (good.replace("ATIF-v2.0", "ATIF-v9.0"), "{}", "not json"):
        try:
            load_session(bad)
        except UnsupportedFormat:
            continue
        raise AssertionError(bad[:50])


def test_paths_are_seen_from_the_workspace() -> None:
    tl = Log().user("x").read("src/a.py").sh(f"cd {ROOT}/src && cat b.py").end().timeline()
    assert [e.reads for e in tl.events if e.reads] == [["src/a.py"], ["src/b.py"]]


def _call(tool: str = "shell", args: dict | None = None, **result: object) -> Log:
    log = Log().user("x")
    log.rec("tool_call", toolCallId="k1", name=tool, args=args or {"command": "ls"})
    return log.rec("tool_result", **{"toolCallId": "k1", "content": "ok", "success": True} | result).end()


def _twice(second: str) -> Log:
    log = Log().user("x")
    for command in ("a", second):
        log.rec("tool_call", toolCallId="k1", name="shell", args={"command": command})
    return log.rec("tool_result", toolCallId="k1", content="ok", success=True).end()


@pytest.mark.parametrize("log", [
    _call("read", {"path": "a", "offset": 0, "limit": 20}), _call("read", {"path": "a", "start_line": True}),
    _call("read", {"path": "a", "start_line": 0, "end_line": -1}), _call(args={"command": "ls", "timeout": float("inf")}),
    _call(exitCode=2**40), _call(content="bad \ud800 half"), _call(content="a\u2028b\x85c\x00"), _twice("a"), _twice("b"),
    Log().user("x").rec("sub_agent_start", subSessionId="sess_test").end(),
    Log().user("x").rec("session_metadata", key="creditSplit", value={"main": float("nan")}).end(),
    Log().user("x").rec("tombstone", kind="compaction", metadata={"compaction": {"tokensBefore": -1}}).rec("assistant", content="s", operationType="Summary").end(),
])
def test_odd_records_still_give_a_valid_session(log) -> None:
    text = log.atif()
    assert validation_errors(text) == []
    load_session(text)
    assert build_timeline(text).events
    assert validation_errors(without_text(text)) == []


def test_a_call_written_twice_counts_once() -> None:
    assert sum(len(s.get("actions", [])) for s in _steps(_twice("a").atif())) == 1
    ids = [a["action_id"] for s in _steps(_twice("b").atif()) for a in s.get("actions", [])]
    assert len(set(ids)) == 2


@pytest.mark.parametrize("skill", [{"description": ""}, {"description": None}, {"name": ""}])
def test_skill_without_description_or_name(skill) -> None:
    log = Log().user("x").end()
    snap = SNAPSHOT | {"skills": [SKILL | skill], "mcp_servers": [{"name": ""}, {"name": "jira"}]}
    text = convert_kiro_session(session_meta=log.meta, lines=log.lines, guidance=snap)
    assert validation_errors(text) == []
    assert _head(text)["agent"]["mcp_servers"] == [{"name": "jira"}]


@pytest.mark.parametrize(("raw", "want"), [
    ("2026-12-01T10:00:00.000Z", "2026-12-01T10:00:00.000Z"), ("2026-12-01T10:00:00", "2026-12-01T10:00:00Z"),
    (1764583200000, "2025-12-01T10:00:00Z"), ("1764583200", "2025-12-01T10:00:00Z"), ("2026-12-01 10:00:00+0530", "2026-12-01T10:00:00+05:30"),
    ("soon", ""), (None, ""), ("9" * 16, ""),
])
def test_times(raw, want) -> None:
    assert rfc3339(raw) == want
    log = Log().user("x").end()
    log.meta["createdAt"] = raw
    lines = [json.dumps(json.loads(ln) | {"timestamp": raw}) for ln in log.lines]
    assert validation_errors(convert_kiro_session(session_meta=log.meta, lines=lines)) == []


def test_error_names_the_place_and_not_the_value() -> None:
    bad = Log().user("x").end().atif().replace("2026-12-01T10:00:01.000Z", "secret words")
    assert problem_place(validation_errors(bad)[0]) in ("schema-violation at trajectory.start_time", "schema-violation at step.start_time")


def test_what_was_loaded_is_in_the_common_format() -> None:
    def _load(ref: str, uri: str) -> dict:
        extra = {"_meta": {"kiro": {"disclosedContext": {"type": "x", "uri": uri}}}}
        return _steps(Log().user("x").tool("load_resource", {"id": ref}, "text", **extra).end().atif())[1]["actions"][0]

    steering = _load("steering::db", f"file://{ROOT}/.kiro/steering/my%20db.md")
    assert steering["canonical"]["skill_activate"]["skill_name"] == "db"
    assert steering["extensions"][EXT]["loaded_path"] == ".kiro/steering/my db.md"
    mine = _load("skill::a", "file:///Users/ana/.kiro/skills/a/SKILL.md")
    assert mine["extensions"][EXT]["loaded_path"] == "~/.kiro/skills/a/SKILL.md"


def test_each_turn_has_the_model_that_worked_on_it() -> None:
    log = Log().model("opus").user("Plan it").say("A plan.").end().user("Go on").say("More.").end()
    log.model("sonnet", files="notes.txt:\nThe current model is haiku.\n").user("Build it").say("Built.").end()
    log.user("The current model is wrong.").say("Oh.").end()
    log.meta["modelId"] = "haiku"  # chosen after the last message, so it did nothing
    for text in (log.atif(), without_text(log.atif())):
        tl = build_timeline(text)
        assert not validation_errors(text) and [t["model"] for t in tl.turns] == ["opus", "opus", "sonnet", "sonnet"]
        assert tl.models == ["opus", "sonnet"] and tl.model == "sonnet"
        assert [(s.get("model") or {}).get("name") for s in _steps(text) if s["source"] == "agent"] == ["opus", "opus", None, None]


def test_the_model_when_the_log_names_none_or_only_its_display_name() -> None:
    old = Log().user("Hi").say("Hi.").end().timeline()
    assert old.models == ["m-1"] and "model" not in old.turns[0]
    log = Log().model("Fast One 2").user("Hi").say("Hi.").end().model("Auto (model selected dynamically on the server)").user("Hi").say("Hi.").end()
    log.meta["contextSnapshotModelDisplay"] = {"modelId": "fast-1", "display": "Fast One 2"}
    assert log.timeline().models == ["fast-1", "auto"]


def test_models_of_copied_turns_do_not_count() -> None:
    log = Log().model("opus").user("Plan it").say("A plan.").end().model("sonnet").user("Build it").say("Built.").end()
    log.meta |= {"parentSessionId": "sess_0", "createdAt": next(r["timestamp"] for r in log.records if r["payload"].get("content") == "Build it")}
    assert log.timeline().models == ["sonnet"]


def _background(sid: str = "sess_kid", **end: object) -> Log:
    """A subagent that works in the background, in the shape that Kiro 3.14 writes: only a job in the log of the session."""
    log = Log().user("Fix add()").tool("invoke_sub_agent", {"name": "fixer", "prompt": "Make add() add"}, "Sub-agent 'fixer' is running in the background")
    call = log.records[-1]["payload"]["toolCallId"]
    log.rec("session_metadata", key="job", value={"event": "started", "jobId": sid, "details": {"kind": "subagent", "agentName": "fixer"}, "cardToolCallId": f"invoke_subagent_{call}"})
    log.say("It is running.").end()
    log.rec("session_metadata", key="job", value={"event": "ended", "jobId": sid, "details": {"kind": "subagent", "files": []}, "status": "completed", "result": "add() adds now"} | end)
    log.turn_no += 1
    return log.rec("user", content=f"[JOB NOTIFICATION]\n\n<notification jobId=\"{sid}\" kind=\"subagent\">", _meta={"kiro": {"notification": {"id": "n"}}}).rec("turn_start").say("I changed src/a.py.").end()


def _kid() -> Log:
    log = Log("sess_kid").user("Make add() add").tool("str_replace", {"path": "src/a.py", "oldStr": "-", "newStr": "+"}).say("add() adds now").end()
    log.meta |= {"parentSessionId": "sess_test", "createdReason": "subagent", "createdAt": "2026-12-01T10:00:02.000Z",
                 "_meta": {"kiro": {"serverSession": {"role": "subagent", "ownerSessionId": "sess_test", "agentId": "fixer"}}}}
    return log


def test_a_subagent_in_the_background_is_part_of_its_session() -> None:
    """Before, the session said that nothing was changed and left out what the subagent had cost."""
    log, kid = _background(), _kid()
    tl = build_timeline(convert_kiro_session(session_meta=log.meta, lines=log.lines, sub_executions={"sess_kid": kid.lines}))
    assert tl.subagents == [{"id": "sess_kid", "name": "fixer", "log_found": True, "edits": ["src/a.py"], "ran_tests": False,
                             "task": "Make add() add", "result": "add() adds now", "went_well": True, "own_session": True}]
    assert [e.note for e in tl.events if e.note.startswith(("subagent", "workflow"))] == ["subagent_started", "subagent_finished"]  # the notification adds nothing
    assert len(tl.users()) == 1 and tl.total_credits() == round(sum(log_credits(log)) + sum(log_credits(kid)), 6)
    s = code_summary(tl, [])
    assert s.files_changed == ["src/a.py"] and s.outcome_reason == UNTESTED
    assert check_claim({"type": "file_changed", "target": "src/a.py", "quote": "I changed src/a.py", "step": 99}, tl)[0] == "unknown"  # not "false"


def log_credits(log: Log) -> list[float]:
    last = [r["payload"]["value"] for r in log.records if r["payload"].get("key") == "creditSplit"][-1]
    return list(last.values())


def test_a_subagent_without_its_log_or_that_failed() -> None:
    log = _background(status="failed", result=None, error="It ran out of time")
    [s] = log.timeline().subagents
    assert (s["log_found"], s["went_well"], s["result"]) == (False, False, "It ran out of time")
    odd = Log().user("x").rec("session_metadata", key="job", value={"event": "started", "jobId": "j-1", "details": {"kind": "shell"}}).rec(
        "session_metadata", key="job", value={"event": "ended", "jobId": "sess_unknown", "details": {}}).say("ok").end()
    assert odd.timeline().subagents == []


def test_the_session_of_a_subagent_knows_its_cost_and_is_no_rewind() -> None:
    kid = _kid()
    tl = kid.timeline()
    assert tl.run["kind"] == "subagent" and tl.run["started_by"] == "sess_test" and not tl.copied_turns
    assert tl.total_credits() == round(sum(log_credits(kid)), 6)  # was unknown
    assert '"forked_from": null' in convert_kiro_session(session_meta=kid.meta, lines=kid.lines)


def test_asking_leave_for_a_subagent_starts_no_turn() -> None:
    """Kiro writes the approval of a subagent's edit under the subagent's id. That counted as a turn of its own."""
    log = Log().user("review").rec("sub_agent_start", subSessionId="s-1", subAgentName="fixer")
    log.rec("pending_interaction", toolCallId="c1", executionId="s-1").rec("interaction_resolved", toolCallId="c1", selectedOption="accept", executionId="s-1")
    log.rec("sub_agent_complete", subSessionId="s-1", response="ok").say("ok").end()
    assert len(log.timeline().turns) == 1


def test_what_subagents_did_counts_for_the_outcome() -> None:
    log = Log().user("review").rec("sub_agent_start", subSessionId="s-1", subAgentName="fixer").rec("sub_agent_complete", subSessionId="s-1", response="ok").say("ok").end()
    did = Log().tool("str_replace", {"path": "src/a.py", "oldStr": "a", "newStr": "b"}).sh("pytest -q", "3 passed")
    tl = build_timeline(convert_kiro_session(session_meta=log.meta, lines=log.lines, sub_executions={"s-1": did.lines}))
    assert code_summary(tl, []).outcome_reason.startswith("Subagents changed code and ran tests")
