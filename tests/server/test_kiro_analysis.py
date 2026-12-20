"""Tests for KiroCLIClient headless backend, turn analysis, quote verification, and suggestions."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest
from sqlalchemy import select

from cli.kiro.sessions import is_internal_eval_path
from server.app.config import settings
from server.app.db import session_scope
from server.app.jobs.handlers import dispatch
from server.app.llm.client import LLMQuotaError, set_llm_client
from server.app.llm.kiro_cli import (
    KiroCLIClient,
    parse_stream_json_output,
    resolve_kiro_binary,
)
from server.app.models import AgentSession, RepoSuggestion, Turn, TurnFinding
from server.app.pipeline.turn_analysis import LLMTurnAnalysisOutput

FIXTURE_DIR = Path(__file__).parents[1] / "fixtures" / "kiro" / "sess_demo_001"


def _make_fake_kiro_cli(tmp_path: Path, response_payload: dict, *, run_error: dict | None = None) -> tuple[Path, Path]:
    """Create an executable fake `kiro-cli` script that logs invocations and emits stream-json."""
    log_file = tmp_path / "kiro_invocations.jsonl"
    script = tmp_path / "fake-kiro-cli"
    resp_json = json.dumps(response_payload)
    err_json = json.dumps(run_error) if run_error else ""

    code = f"""#!/usr/bin/env python3
import json, os, sys
log_path = {str(log_file)!r}
stdin_text = "" if "--delete-session" in sys.argv else sys.stdin.read()
with open(log_path, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd(), "stdin_len": len(stdin_text)}}) + "\\n")
if "--delete-session" in sys.argv:
    sys.exit(0)
err_raw = {err_json!r}
if err_raw:
    print(json.dumps({{"type": "runError", "data": json.loads(err_raw)}}))
    sys.exit(1)
print(json.dumps({{"type": "session_start", "sessionId": "sess_eval_tmp_99"}}))
print(json.dumps({{"params": {{"sessionId": "sess_eval_tmp_99", "update": {{"sessionUpdate": "agent_message_chunk", "content": {{"text": {resp_json!r}}}}}}}}}))
"""
    script.write_text(code, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script, log_file


def _turn_payload(session_id: str, turn_index: int, lines: list[str], *, sub_execs: dict | None = None) -> dict:
    return {
        "schema_version": 1,
        "agent": "kiro-v3",
        "capture_mode": "full",
        "repo": {"owner": "acme", "name": "payments-api", "default_branch": "main"},
        "session": {
            "session_id": session_id,
            "schema_version": "1.0.0",
            "title": f"Session {session_id}",
            "agent_mode": "default",
            "model_id": "claude-sonnet-4",
            "workspace_paths": ["/tmp/payments-api"],
        },
        "turn_index": turn_index,
        "lines": lines,
        "sub_executions": sub_execs or {},
        "workspace_snapshot": {
            "steering": [{"path": ".kiro/steering/api-standards.md", "inclusion": "always", "text": "Always use retry_http."}],
            "skills": [{"name": "db-migrate", "description": "Run alembic check on schema edits"}],
            "mcp_servers": [{"name": "jira"}],
            "specs": [],
        },
        "redactions": {},
    }


@pytest.mark.asyncio
async def test_kiro_cli_client_flags_anti_recursion_and_cleanup(tmp_path: Path):
    state_dir = tmp_path / "unpack_state"
    stage_dir = state_dir / "eval-stage"
    fake_out = {
        "findings": [],
        "session_summary_update": "Reviewed billing_client.py",
        "open_requests": ["Add timeout=5"],
    }
    fake_bin, log_file = _make_fake_kiro_cli(tmp_path, fake_out)

    client = KiroCLIClient(binary=str(fake_bin), effort="low", model="", stage_dir=stage_dir)
    raw = await client.generate_json(
        model="gemini-3.1-flash-lite",
        system_prompt="Analyze turn",
        user_prompt="Transcript here",
        response_schema=LLMTurnAnalysisOutput,
        temperature=0.0,
        max_output_tokens=2048,
        timeout_s=30,
    )

    assert json.loads(raw.text)["session_summary_update"] == "Reviewed billing_client.py"
    invocations = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
    assert len(invocations) == 2

    # First call: headless V3 stream-json with zero trusted tools in isolated eval-stage dir
    call1 = invocations[0]
    assert call1["argv"] == [
        "chat",
        "--v3",
        "--no-interactive",
        "--trust-workspace",
        "--output-format",
        "stream-json",
        "--trust-tools=",
        "--effort",
        "low",
    ]
    assert is_internal_eval_path(call1["cwd"], state_dir=state_dir) is True
    assert call1["stdin_len"] > 50

    # Second call: cleanup of temporary evaluator session
    assert invocations[1]["argv"] == ["chat", "--v3", "--delete-session", "sess_eval_tmp_99"]


@pytest.mark.asyncio
async def test_kiro_cli_client_raises_quota_error_on_throttling(tmp_path: Path):
    fake_bin, _ = _make_fake_kiro_cli(
        tmp_path,
        {},
        run_error={"sessionId": "sess_err_1", "errorType": "ThrottlingException", "message": "Rate limit exceeded"},
    )
    client = KiroCLIClient(binary=str(fake_bin), stage_dir=tmp_path / "stage")
    with pytest.raises(LLMQuotaError):
        await client.generate_json(
            model="",
            system_prompt="s",
            user_prompt="u",
            response_schema=LLMTurnAnalysisOutput,
            temperature=None,
            max_output_tokens=512,
            timeout_s=15,
        )


def test_parse_stream_json_strips_ansi_and_handles_plain_json():
    text, sid, err = parse_stream_json_output('\x1b[32m{"findings": []}\x1b[0m')
    assert text == '{"findings": []}'
    assert sid is None
    assert err is None


@pytest.mark.asyncio
async def test_turn_analysis_end_to_end_verifies_quotes_and_builds_suggestions(client, monkeypatch, tmp_path: Path):
    monkeypatch.setattr(settings, "DEV_VIEWER_LOGIN", "local-dev")
    monkeypatch.setattr(settings, "ANALYSIS_ENABLED", True)
    monkeypatch.setattr(settings, "LLM_MAX_CALLS_PER_DAY", 50)

    all_lines = (FIXTURE_DIR / "messages.jsonl").read_text(encoding="utf-8").splitlines()
    sub_lines = (FIXTURE_DIR / "sub-executions" / "sub_review_01.jsonl").read_text(encoding="utf-8").splitlines()
    t1_lines = all_lines[:23]
    t3_lines = all_lines[33:]  # trivial "Thanks!" turn

    fake_llm_output = {
        "findings": [
            {
                "kind": "behaviour",
                "type": "correction",
                "statement": "Always use retry_http instead of installing new packages",
                "rule_ref": ".kiro/steering/api-standards.md",
                "quote": "Do not add new dependencies; use retry_http",  # verbatim -> KEPT
            },
            {
                "kind": "behaviour",
                "type": "skill_unused",
                "statement": "Use db-migrate skill when modifying schemas",
                "rule_ref": "skill:db-migrate",
                "quote": "Add retry handling to billing_client.py",  # verbatim -> KEPT
            },
            {
                "kind": "behaviour",
                "type": "rule_ignored",
                "statement": "Hallucinated rule",
                "quote": "this quote never appeared in the transcript",  # NOT verbatim -> REJECTED
            },
        ],
        "session_summary_update": "Denied tenacity install; used retry_http.",
        "open_requests": ["Verify staging-auth retry timeout"],
    }
    fake_bin, log_file = _make_fake_kiro_cli(tmp_path, fake_llm_output)
    kiro_llm = KiroCLIClient(binary=str(fake_bin), stage_dir=tmp_path / "eval-stage")
    set_llm_client(kiro_llm)

    try:
        # Ingest Turn 1 in two separate sessions + trivial Turn 3 in session 1
        r1 = await client.post(
            "/v1/ingest/turn",
            content=json.dumps(_turn_payload("sess_a", 1, t1_lines, sub_execs={"sub_review_01": sub_lines})).encode(),
            headers={"Content-Type": "application/json"},
        )
        assert r1.status_code == 202
        t1_id = r1.json()["turn_id"]

        r3 = await client.post(
            "/v1/ingest/turn",
            content=json.dumps(_turn_payload("sess_a", 2, t3_lines)).encode(),
            headers={"Content-Type": "application/json"},
        )
        assert r3.status_code == 202
        t3_id = r3.json()["turn_id"]

        r2 = await client.post(
            "/v1/ingest/turn",
            content=json.dumps(_turn_payload("sess_b", 1, t1_lines, sub_execs={"sub_review_01": sub_lines})).encode(),
            headers={"Content-Type": "application/json"},
        )
        assert r2.status_code == 202
        t2_id = r2.json()["turn_id"]

        # Run worker jobs
        res1 = await dispatch("analyze_turn", {"turn_id": t1_id})
        assert res1["status"] == "done"
        assert res1["rejected_llm"] == 1  # hallucinated quote dropped!
        assert res1["analysis_model"] == "claude-haiku-4.5"

        res3 = await dispatch("analyze_turn", {"turn_id": t3_id})
        assert res3["status"] == "done"
        assert res3["analysis_model"] is None  # trivial turn skipped LLM!

        res2 = await dispatch("analyze_turn", {"turn_id": t2_id})
        assert res2["status"] == "done"

        # Fake kiro-cli was invoked for Turn 1 (sess_a) and Turn 1 (sess_b), NOT trivial Turn 3
        invocations = [json.loads(ln) for ln in log_file.read_text(encoding="utf-8").splitlines()]
        chat_calls = [inv for inv in invocations if "--delete-session" not in inv["argv"]]
        assert len(chat_calls) == 2

        async with session_scope() as db:
            sess_a = (
                await db.execute(select(AgentSession).where(AgentSession.external_session_id == "sess_a"))
            ).scalar_one()
            assert "retry_http" in sess_a.running_state.get("summary", "")

            findings = (await db.execute(select(TurnFinding).where(TurnFinding.turn_id == t1_id))).scalars().all()
            assert any(f.source == "tier0" and f.entity_key == "mcp:jira" and f.type == "retry_loop" for f in findings)
            assert any(f.source == "llm" and f.type == "correction" for f in findings)
            assert not any("Hallucinated" in f.statement for f in findings)
            # Individual findings never stamp whole-turn credits
            assert all(float(f.cost_credits or 0.0) == 0.0 for f in findings)

            # Tier 1 is observation-only (1x): never auto-mints RepoSuggestion rows (Tier 3 owns repo_suggestions)
            sugs = (await db.execute(select(RepoSuggestion))).scalars().all()
            assert sugs == []
    finally:
        set_llm_client(None)


@pytest.mark.asyncio
async def test_daily_call_cap_degrades_gracefully_keeping_tier0(client, monkeypatch):
    monkeypatch.setattr(settings, "DEV_VIEWER_LOGIN", "local-dev")
    monkeypatch.setattr(settings, "ANALYSIS_ENABLED", True)
    monkeypatch.setattr(settings, "LLM_MAX_CALLS_PER_DAY", 0)

    t1_lines = (FIXTURE_DIR / "messages.jsonl").read_text(encoding="utf-8").splitlines()[:23]
    r = await client.post(
        "/v1/ingest/turn",
        content=json.dumps(_turn_payload("sess_cap", 1, t1_lines)).encode(),
        headers={"Content-Type": "application/json"},
    )
    tid = r.json()["turn_id"]
    res = await dispatch("analyze_turn", {"turn_id": tid})
    assert res["status"] == "done"
    assert res["analysis_model"] is None
    assert "daily analysis cap reached" in (res["analysis_error"] or "")

    async with session_scope() as db:
        turn = await db.get(Turn, tid)
        assert turn is not None and turn.status == "done"
        findings = (await db.execute(select(TurnFinding).where(TurnFinding.turn_id == tid))).scalars().all()
        assert len(findings) >= 1  # Tier 0 findings still saved!


def test_real_kiro_cli_binary_detected_when_installed():
    expected = Path.home() / ".local" / "bin" / "kiro-cli"
    if expected.is_file() and os.access(expected, os.X_OK):
        found = resolve_kiro_binary()
        assert found is not None
        assert Path(found).name == "kiro-cli"


def test_parse_live_kiro_3_10_3_stream_json():
    stream = "\n".join(
        [
            json.dumps(
                {
                    "type": "sessionUpdate",
                    "data": {
                        "sessionId": "sess_live_999",
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": '{"findings": []}'},
                        },
                    },
                }
            ),
            json.dumps(
                {
                    "type": "metadata",
                    "data": {"sessionId": "sess_live_999", "meteringUsage": [{"value": 0.02, "unit": "credit"}]},
                }
            ),
            json.dumps(
                {
                    "type": "runFinished",
                    "data": {
                        "sessionId": "sess_live_999",
                        "status": "success",
                        "stopReason": "end_turn",
                        "finalText": '{"findings": []}',
                        "finalTextTruncated": False,
                    },
                }
            ),
        ]
    )
    text, sid, err = parse_stream_json_output(stream)
    assert err is None
    assert sid == "sess_live_999"
    assert json.loads(text) == {"findings": []}


@pytest.mark.asyncio
async def test_multi_turn_context_handoff_context_overload_and_reanalyze(client, monkeypatch):
    """Verify Turn 2 receives Turn 1 context + context_trajectory, ellipsis quotes work, and /reanalyze queues turns."""
    from server.app.llm.client import RawLLMResponse

    monkeypatch.setattr(settings, "DEV_VIEWER_LOGIN", "local-dev")
    monkeypatch.setattr(settings, "ANALYSIS_ENABLED", True)
    monkeypatch.setattr(settings, "LLM_MAX_CALLS_PER_DAY", 50)

    all_lines = (FIXTURE_DIR / "messages.jsonl").read_text(encoding="utf-8").splitlines()
    t1_lines = all_lines[:23]
    t2_lines = all_lines[23:36]

    captured_prompts: list[str] = []

    class _RecordingLLM:
        async def generate_json(self, *, model, system_prompt, user_prompt, response_schema, temperature, max_output_tokens, timeout_s):
            captured_prompts.append(user_prompt)
            if len(captured_prompts) == 1:
                out = {
                    "findings": [],
                    "session_goal": "Add resilient retry wrapper",
                    "session_summary_update": "Turn 1 attempted tenacity; user requested retry_http.",
                    "established_decisions": ["Always use retry_http instead of raw requests"],
                    "open_requests": [],
                    "context_assessment": {
                        "useful_context": [".kiro/steering/api-standards.md"],
                        "unhelpful_or_noisy_context": [],
                        "overload_cause": "",
                    },
                }
            else:
                out = {
                    "findings": [
                        {
                            "kind": "context",
                            "type": "context_overload",
                            "statement": "Scope api-standards.md to fileMatch to avoid context bloat",
                            "rule_ref": ".kiro/steering/api-standards.md",
                            # Ellipsis-shortened quote matching Turn 2 prompt!
                            "quote": "revert that change ... tests/test_billing.py",
                        }
                    ],
                    "session_goal": "Add resilient retry wrapper",
                    "session_summary_update": "Reverted and applied retry_http.",
                    "established_decisions": ["Always use retry_http instead of raw requests"],
                    "open_requests": [],
                    "context_assessment": {
                        "useful_context": ["Turn 1 decision on retry_http"],
                        "unhelpful_or_noisy_context": [".kiro/steering/api-standards.md"],
                        "overload_cause": "Oversized always-loaded steering file",
                    },
                }
            return RawLLMResponse(text=json.dumps(out), model="claude-haiku-5.5", input_tokens=100, output_tokens=60)

    set_llm_client(_RecordingLLM())
    try:
        r1 = await client.post(
            "/v1/ingest/turn",
            content=json.dumps(_turn_payload("sess_mt", 1, t1_lines)).encode(),
            headers={"Content-Type": "application/json"},
        )
        r2 = await client.post(
            "/v1/ingest/turn",
            content=json.dumps(_turn_payload("sess_mt", 2, t2_lines)).encode(),
            headers={"Content-Type": "application/json"},
        )
        t1_id = r1.json()["turn_id"]
        t2_id = r2.json()["turn_id"]

        res1 = await dispatch("analyze_turn", {"turn_id": t1_id})
        res2 = await dispatch("analyze_turn", {"turn_id": t2_id})
        assert res1["status"] == "done"
        assert res2["status"] == "done"
        assert res2["rejected_llm"] == 0
        assert len(captured_prompts) == 2

        # Turn 2 prompt MUST include Turn 1's immediate context, established decisions, and trajectory!
        p2 = captured_prompts[1]
        assert "IMMEDIATE PREVIOUS TURN (Turn 1)" in p2
        assert "Add retry handling to billing_client.py" in p2
        assert "Always use retry_http instead of raw requests" in p2
        assert "Context window trajectory: T1:" in p2

        # Context assessment and context finding are persisted and returned via session API
        sresp = await client.get("/api/local/kiro/sessions/sess_mt")
        assert sresp.status_code == 200
        t2_view = sresp.json()["turns"][1]
        assert t2_view["context_assessment"]["overload_cause"] == "Oversized always-loaded steering file"
        assert any(f["kind"] == "context" and f["type"] == "context_overload" for f in t2_view["findings"])

        # Reanalyze endpoint re-queues both turns in order
        re_resp = await client.post("/api/local/kiro/reanalyze", json={"owner": "acme", "name": "payments-api"})
        assert re_resp.status_code == 200
        assert re_resp.json()["queued_turns"] == 2
    finally:
        set_llm_client(None)


def test_lenient_llm_schema_coerces_quirks_and_extracts_embedded_json():
    from server.app.llm.client import _parse_json
    from server.app.llm.kiro_cli import extract_json_object
    from server.app.pipeline.turn_analysis import LLMTurnAnalysisOutput

    # 1) Multiple JSON blocks with prose in between -> extracts the last valid JSON object
    tricky_text = (
        '{"note": "scratch"} Here is my evaluation after checking {braces} in the log:\n'
        '```json {"turn_evaluation": {"goal_summary": "ok"}} ```'
    )
    extracted = extract_json_object(tricky_text)
    assert json.loads(extracted) == {"turn_evaluation": {"goal_summary": "ok"}}

    # 2) Common LLM formatting quirks: nulls for strings/lists, overlong text, US spelling "behavior",
    # single-string list, unknown finding type, and a malformed finding missing quote.
    quirky_payload = {
        "turn_evaluation": {
            "goal_summary": "x" * 350,
            "outcome_achieved": "y" * 400,
            "alignment": "partially_aligned",
            "deviation_reason": None,
            "efficiency": "loop",
            "wasted_effort_notes": None,
            "skills_used": "deploy-skill",
            "skills_missed": None,
        },
        "findings": [
            {
                "kind": "behavior",  # US spelling -> normalised to "behaviour"
                "type": "invented_type_name",  # unknown -> "other"
                "statement": "z" * 420,
                "quote": "verbatim quote from turn",
            },
            {
                "kind": "tool",
                "type": "wrong_tool",
                "statement": "missing quote entry",
                "quote": "",  # dropped instead of failing the whole turn
            },
        ],
        "session_goal": None,
        "established_decisions": None,
        "context_assessment": {
            "useful_context": None,
            "unhelpful_or_noisy_context": "stale.md",
            "overload_cause": None,
        },
    }
    parsed = _parse_json(json.dumps(quirky_payload), LLMTurnAnalysisOutput)
    assert len(parsed.turn_evaluation.goal_summary) == 240
    assert len(parsed.turn_evaluation.outcome_achieved) == 260
    assert parsed.turn_evaluation.alignment == "partial"
    assert parsed.turn_evaluation.deviation_reason == ""
    assert parsed.turn_evaluation.efficiency == "looped"
    assert parsed.turn_evaluation.skills_used == ["deploy-skill"]
    assert parsed.turn_evaluation.skills_missed == []
    assert len(parsed.findings) == 1
    assert parsed.findings[0].kind == "behaviour"
    assert parsed.findings[0].type == "other"
    assert len(parsed.findings[0].statement) == 300
    assert parsed.context_assessment.unhelpful_or_noisy_context == ["stale.md"]
    assert parsed.context_assessment.overload_cause == ""

