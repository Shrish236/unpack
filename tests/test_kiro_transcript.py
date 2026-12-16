"""Unit tests for the native Kiro V3 transcript parser and Tier 0 signal extractor."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from server.app.pipeline.kiro_transcript import (
    extract_tier0_signals,
    parse_kiro_session,
    record_dedupe_key,
    slice_completed_turns,
)

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "kiro" / "sess_demo_001"


def _load_fixture() -> tuple[dict, list[str], dict[str, list[str]]]:
    meta = json.loads((FIXTURE_DIR / "session.json").read_text(encoding="utf-8"))
    lines = (FIXTURE_DIR / "messages.jsonl").read_text(encoding="utf-8").splitlines()
    sub_dir = FIXTURE_DIR / "sub-executions"
    subs = {p.stem: p.read_text(encoding="utf-8").splitlines() for p in sub_dir.glob("*.jsonl")}
    return meta, lines, subs


def test_parse_golden_fixture_turns_and_quirks():
    meta, lines, subs = _load_fixture()
    parsed = parse_kiro_session(session_meta=meta, lines=lines, sub_executions=subs)

    assert parsed.meta.session_id == "sess_demo_001"
    assert parsed.meta.schema_version == "1.0.0"
    assert parsed.meta.model_id == "claude-sonnet-4"
    assert parsed.meta.workspace_paths == ["/tmp/example-payments-api"]
    assert parsed.malformed_lines == 0
    assert parsed.duplicate_records_skipped == 0
    assert parsed.unknown_record_types == ["future_unknown_event"]
    assert len(parsed.turns) == 3

    # Turn 1: prompt bound across turn_start, steering, omitted reasoning, duplicate approval IDs, MCP, subagent
    t1 = parsed.turns[0]
    assert t1.turn_index == 1
    assert t1.execution_id == "exec-1"
    assert t1.is_complete is True
    assert t1.stop_reason == "end_turn"
    assert "billing_client.py" in t1.prompt
    assert t1.steering_loaded == [".kiro/steering/api-standards.md"]
    assert t1.reasoning_blocks == []  # literal "..." omitted reasoning is dropped
    assert t1.credits == 0.42
    assert t1.duration_ms == 27000
    assert t1.request_ids == ["req-a", "req-b"]

    # Duplicate approval ID `rec-perm-1` with different payloads must BOTH be counted
    assert len(t1.denials) == 1
    assert t1.denials[0].tool_name == "run_command"
    assert t1.denials[0].target == "pip install tenacity"
    assert t1.denials[0].prompt_count == 2
    assert "retry_http" in t1.denials[0].reason

    # MCP tool parsing
    mcp_calls = [tc for tc in t1.tool_calls if tc.is_mcp]
    assert len(mcp_calls) == 2
    assert mcp_calls[0].mcp_server == "jira"
    assert mcp_calls[0].mcp_tool == "get_issue"
    assert all(tc.is_error for tc in mcp_calls)

    # Subagent transcript linked to parent turn
    assert len(t1.subagents) == 1
    sub = t1.subagents[0]
    assert sub.sub_session_id == "sub_review_01"
    assert sub.agent_name == "code-reviewer"
    assert len(sub.tool_calls) == 1
    assert sub.tool_calls[0].path == "src/http_utils.py"
    assert "retry_http" in sub.final_output

    # Turn 2: checkpoint revert, mid-turn steer, synthetic steer delivery, pytest failure, displayError, real reasoning
    t2 = parsed.turns[1]
    assert t2.turn_index == 2
    assert t2.checkpoint_reverted is True
    assert t2.mid_turn_steers == ["Also make sure you pass timeout=5"]
    assert any(ci.get("kind") == "synthetic_user_message" for ci in t2.context_injections)
    assert t2.reasoning_blocks == ["The timeout parameter needs to be explicitly forwarded."]
    assert len(t2.display_errors) == 1
    assert t2.display_errors[0]["error_type"] == "ThrottlingException"
    assert t2.unknown_record_types == ["future_unknown_event"]

    # Turn 3: trivial Q&A turn
    t3 = parsed.turns[2]
    assert t3.turn_index == 3
    assert t3.prompt == "Thanks!"
    assert t3.tool_calls == []
    assert t3.credits == 0.02


def test_tier0_signals_entities_and_llm_gating():
    meta, lines, subs = _load_fixture()
    parsed = parse_kiro_session(session_meta=meta, lines=lines, sub_executions=subs)

    # Turn 1: edits, denial, MCP retry loop, host, package -> LLM should run
    s1 = extract_tier0_signals(parsed.turns[0])
    assert s1["edited_files"] == ["src/billing_client.py"]
    assert s1["failed_tool_calls"] == 3  # 1 denied pip install + 2 failed jira calls
    assert len(s1["retry_loops"]) == 1
    assert "mcp_jira_get_issue" in s1["retry_loops"][0]["target"]
    entity_keys = {(e["kind"], e["canonical_key"], e["failed"]) for e in s1["entities"]}
    assert ("mcp_server", "mcp:jira", True) in entity_keys
    assert ("host", "host:staging-auth.acme.internal", True) in entity_keys
    assert ("package", "pkg:tenacity", True) in entity_keys
    flag_names_1 = {f["flag"] for f in s1["flags"]}
    assert {"permission_denied", "retry_loop", "tool_error", "new_dependency"} <= flag_names_1
    assert s1["should_run_llm"] is True

    # Turn 2: checkpoint revert, mid-turn steer, failing pytest, displayError, correction heuristic
    s2 = extract_tier0_signals(parsed.turns[1])
    entity_keys_2 = {(e["kind"], e["canonical_key"], e["failed"]) for e in s2["entities"]}
    assert ("test", "test:tests/test_billing.py", True) in entity_keys_2
    assert ("provider", "provider:throttlingexception", True) in entity_keys_2
    flag_names_2 = {f["flag"] for f in s2["flags"]}
    assert {
        "checkpoint_revert",
        "mid_turn_steer",
        "display_error",
        "correction_heuristic",
        "tool_error",
    } <= flag_names_2
    assert s2["should_run_llm"] is True

    # Turn 3: trivial "Thanks!" turn -> skip LLM to conserve Kiro credits
    s3 = extract_tier0_signals(parsed.turns[2])
    assert s3["total_tool_calls"] == 0
    assert s3["flags"] == []
    assert s3["should_run_llm"] is False
    assert s3["llm_reasons"] == []


def test_exact_replay_dedupes_while_same_id_different_body_stays():
    line_a = '{"id":"dup-1","timestamp":"2026-12-15T10:00:01Z","payload":{"type":"pending_interaction","executionId":"e1","toolCallId":"t1","attempt":1}}'
    line_b = '{"id":"dup-1","timestamp":"2026-12-15T10:00:02Z","payload":{"type":"pending_interaction","executionId":"e1","toolCallId":"t1","attempt":2}}'
    assert record_dedupe_key(json.loads(line_a), line_a) != record_dedupe_key(json.loads(line_b), line_b)

    lines = [
        '{"id":"u1","timestamp":"2026-12-15T10:00:00Z","payload":{"type":"user","content":"Run deploy"}}',
        '{"id":"s1","timestamp":"2026-12-15T10:00:01Z","payload":{"type":"turn_start","executionId":"e1"}}',
        line_a,
        line_a,  # exact crash replay -> skipped
        line_b,  # second approval prompt reusing same id -> kept
        '{"id":"r1","timestamp":"2026-12-15T10:00:03Z","payload":{"type":"interaction_resolved","executionId":"e1","toolCallId":"t1","decision":"deny"}}',
        "not-json-at-all",
        '{"id":"e1-end","timestamp":"2026-12-15T10:00:04Z","payload":{"type":"turn_end","executionId":"e1","stopReason":"cancelled"}}',
    ]
    parsed = parse_kiro_session(session_meta={"id": "sess_x"}, lines=lines)
    assert parsed.duplicate_records_skipped == 1
    assert parsed.malformed_lines == 1
    assert len(parsed.turns) == 1
    assert parsed.turns[0].denials[0].prompt_count == 2
    assert parsed.turns[0].cancelled is True


def test_slice_completed_turns_holds_incomplete_trailing_turn():
    _, lines, _ = _load_fixture()
    # Append an in-progress turn 4 with no turn_end yet
    trailing = [
        '{"id":"rec-039","timestamp":"2026-12-15T10:06:00Z","payload":{"type":"user","content":"Check logs"}}',
        '{"id":"rec-040","timestamp":"2026-12-15T10:06:01Z","payload":{"type":"turn_start","executionId":"exec-4"}}',
    ]
    chunks, remainder = slice_completed_turns(lines + trailing)
    assert len(chunks) == 3
    assert len(remainder) == 2

    # Parsing chunk 2 independently with start_turn_index=2 preserves prompt + turn index
    single = parse_kiro_session(session_meta={"id": "sess_demo_001"}, lines=chunks[1], start_turn_index=2)
    assert len(single.turns) == 1
    assert single.turns[0].turn_index == 2
    assert "revert that change" in single.turns[0].prompt


def test_searchable_texts_supports_verbatim_quote_verification():
    meta, lines, subs = _load_fixture()
    parsed = parse_kiro_session(session_meta=meta, lines=lines, sub_executions=subs)
    blob = "\n".join(parsed.turns[0].searchable_texts())
    assert "Add retry handling to billing_client.py" in blob
    assert "Do not add new dependencies; use retry_http" in blob
    assert "503 Service Unavailable" in blob
    assert "Use retry_http from src/http_utils.py" in blob


def test_parse_live_kiro_3_10_3_record_shapes():
    """Verify exact on-disk JSONL shapes emitted by kiro-cli 3.10.3."""
    lines = [
        {
            "id": "u1",
            "timestamp": "2026-12-15T18:30:57.459Z",
            "payload": {"type": "user", "content": "Read math_utils.py"},
        },
        {
            "id": "ts1",
            "timestamp": "2026-12-15T18:30:57.521Z",
            "payload": {"type": "turn_start", "executionId": "exec-live", "turnId": "exec-live"},
        },
        {
            "id": "st1",
            "timestamp": "2026-12-15T18:30:57.604Z",
            "payload": {
                "type": "steering_inclusion",
                "documents": ["file:///tmp/demo/.kiro/steering/style.md"],
                "executionId": "exec-live",
            },
        },
        {
            "id": "tc1",
            "timestamp": "2026-12-15T18:30:58.549Z",
            "payload": {
                "type": "tool_call",
                "toolCallId": "call_1",
                "toolName": "read_file",
                "args": {"path": "/missing/math_utils.py"},
                "executionId": "exec-live",
            },
        },
        {
            "id": "tr1",
            "timestamp": "2026-12-15T18:30:58.688Z",
            "payload": {
                "type": "tool_result",
                "toolCallId": "call_1",
                "content": "ENOENT: no such file",
                "success": False,
                "status": "failed",
                "executionId": "exec-live",
            },
        },
        {
            "id": "us1",
            "timestamp": "2026-12-15T18:31:02.804Z",
            "payload": {
                "type": "usage_summary",
                "promptTurnSummaries": [
                    {"unit": "credit", "unitPlural": "credits", "usage": 0.03439, "usedTools": ["read_file"]}
                ],
                "elapsedTime": 5264,
                "status": "success",
                "executionId": "exec-live",
            },
        },
        {
            "id": "se1",
            "timestamp": "2026-12-15T18:31:02.805Z",
            "payload": {"type": "session_event", "category": "session_pause", "context": {"executionId": "exec-live"}},
        },
        {
            "id": "te1",
            "timestamp": "2026-12-15T18:31:02.785Z",
            "payload": {"type": "turn_end", "stopReason": "end_turn", "executionId": "exec-live"},
        },
    ]
    parsed = parse_kiro_session(session_meta={"id": "sess_live", "modelId": "qwen3-coder-next"}, lines=lines)
    assert parsed.unknown_record_types == []
    assert len(parsed.turns) == 1
    turn = parsed.turns[0]
    assert turn.credits == pytest.approx(0.03439, abs=1e-5)
    assert turn.duration_ms == 5264
    assert turn.steering_loaded == [".kiro/steering/style.md"]
    assert len(turn.tool_calls) == 1
    assert turn.tool_calls[0].is_error is True
    assert turn.tool_calls[0].status == "error"

    tier0 = extract_tier0_signals(turn)
    assert tier0["failed_tool_calls"] == 1
    assert tier0["should_run_llm"] is True


def test_context_telemetry_and_friction_noise_filter():
    """Verify contextUsage/compaction/spike telemetry and benign 1-off tool noise suppression."""
    from server.app.pipeline.turn_analysis import deterministic_turn_findings

    lines = [
        {"id": "u1", "timestamp": "2026-12-16T10:00:00Z", "payload": {"type": "user", "content": "Fix parser"}},
        {"id": "ts1", "timestamp": "2026-12-16T10:00:01Z", "payload": {"type": "turn_start", "executionId": "e1"}},
        {
            "id": "ctx1",
            "timestamp": "2026-12-16T10:00:02Z",
            "payload": {"type": "session_metadata", "key": "contextUsage", "value": {"usagePercentage": 72.5}, "executionId": "e1"},
        },
        {
            "id": "sum1",
            "timestamp": "2026-12-16T10:00:03Z",
            "payload": {"type": "assistant", "operationType": "Summary", "content": "Compacted older messages", "executionId": "e1"},
        },
        # Benign single grep miss (exit code 1)
        {"id": "c1", "timestamp": "2026-12-16T10:00:04Z", "payload": {"type": "tool_call", "toolCallId": "tc1", "toolName": "execute_bash", "args": {"command": "grep foo bar.py"}, "executionId": "e1"}},
        {"id": "r1", "timestamp": "2026-12-16T10:00:05Z", "payload": {"type": "tool_result", "toolCallId": "tc1", "content": "", "exitCode": 1, "executionId": "e1"}},
        # Normal TDD: pytest fails once, then passes in same turn (recovered)
        {"id": "c2", "timestamp": "2026-12-16T10:00:06Z", "payload": {"type": "tool_call", "toolCallId": "tc2", "toolName": "execute_bash", "args": {"command": "pytest tests/test_a.py"}, "executionId": "e1"}},
        {"id": "r2", "timestamp": "2026-12-16T10:00:07Z", "payload": {"type": "tool_result", "toolCallId": "tc2", "content": "1 failed", "exitCode": 1, "executionId": "e1"}},
        {"id": "c3", "timestamp": "2026-12-16T10:00:08Z", "payload": {"type": "tool_call", "toolCallId": "tc3", "toolName": "execute_bash", "args": {"command": "pytest tests/test_a.py"}, "executionId": "e1"}},
        {"id": "r3", "timestamp": "2026-12-16T10:00:09Z", "payload": {"type": "tool_result", "toolCallId": "tc3", "content": "1 passed", "exitCode": 0, "executionId": "e1"}},
        {"id": "te1", "timestamp": "2026-12-16T10:00:10Z", "payload": {"type": "turn_end", "stopReason": "end_turn", "executionId": "e1"}},
    ]
    parsed = parse_kiro_session(session_meta={"id": "sess_ctx"}, lines=lines)
    turn = parsed.turns[0]
    assert turn.context_usage_pct == pytest.approx(72.5)

    tier0 = extract_tier0_signals(turn, prev_context_usage_pct=45.0)
    flag_names = {f["flag"] for f in tier0["flags"]}
    assert {"context_high", "context_compacted", "context_spike"} <= flag_names
    assert tier0["context_delta_pct"] == pytest.approx(27.5)
    assert "context_pressure" in tier0["llm_reasons"]

    # Both the 1-off grep miss and the recovered TDD pytest failure should be filtered out of Tier 0 friction findings!
    det = deterministic_turn_findings(turn, tier0)
    assert det == []
