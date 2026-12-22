"""Kiro sessions to ATIF."""

from __future__ import annotations

import json

import atif

from tests.kiro_log import ROOT, Log
from unpack_core.kiro_atif import MAX_TEXT
from unpack_core.schema import EXT, UnsupportedFormat, load_session, validation_errors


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
    assert tl.subagents == [{"id": "s-1", "name": "reviewer", "log_found": True, "edits": ["src/a.py"], "ran_tests": False}]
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
