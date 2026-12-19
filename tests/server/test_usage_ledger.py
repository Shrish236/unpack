"""Tests for universal analysis LLM usage ledger and Kiro stream-json credit metering."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from server.app.db import session_scope
from server.app.llm.client import LLMCallRecord
from server.app.llm.kiro_cli import parse_stream_json_events
from server.app.llm.usage_ledger import record_llm_runs, summarize_analysis_usage
from server.app.models import AnalysisLLMRun, Repo


def test_parse_stream_json_events_extracts_kiro_credits_and_mcp_tool_calls():
    stream = "\n".join(
        [
            json.dumps(
                {
                    "type": "sessionUpdate",
                    "data": {
                        "sessionId": "sess_metered_01",
                        "update": {
                            "sessionUpdate": "tool_call",
                            "toolCallId": "tc_1",
                            "title": "unpack_db/get_turn_detail",
                        },
                    },
                }
            ),
            json.dumps(
                {
                    "type": "metadata",
                    "data": {
                        "sessionId": "sess_metered_01",
                        "meteringUsage": [{"value": 0.04, "unit": "credit"}],
                    },
                }
            ),
            json.dumps(
                {
                    "type": "sessionUpdate",
                    "data": {
                        "sessionId": "sess_metered_01",
                        "update": {
                            "sessionUpdate": "tool_call",
                            "toolCallId": "tc_2",
                            "title": "unpack_db/get_workspace_config",
                        },
                    },
                }
            ),
            json.dumps(
                {
                    "type": "metadata",
                    "data": {
                        "sessionId": "sess_metered_01",
                        "meteringUsage": [{"value": 0.03, "unit": "credit"}],
                    },
                }
            ),
            json.dumps(
                {
                    "type": "runFinished",
                    "data": {
                        "sessionId": "sess_metered_01",
                        "status": "success",
                        "finalText": '{"ok": true}',
                        "finalTextTruncated": False,
                    },
                }
            ),
        ]
    )
    res = parse_stream_json_events(stream)
    assert res.run_error is None
    assert res.session_id == "sess_metered_01"
    assert res.credits_used == pytest.approx(0.07, abs=1e-6)
    assert res.mcp_tool_calls == 2
    assert json.loads(res.text) == {"ok": True}


@pytest.mark.asyncio
async def test_usage_ledger_records_harness_credits_and_api_tokens(client):
    async with session_scope() as db:
        repo = Repo(owner="acme", name="ledger-test", remote_url="https://github.com/acme/ledger-test.git")
        db.add(repo)
        await db.flush()
        repo_id = int(repo.id)

        await record_llm_runs(
            db,
            [
                LLMCallRecord(
                    purpose="kiro_turn",
                    model="claude-haiku-5.5",
                    attempt=1,
                    prompt_version=2,
                    credits_used=0.05,
                    billing_unit="credit",
                    backend="kiro",
                    execution_mode="harness_cli",
                    effort="low",
                    latency_ms=1200,
                    status="ok",
                    external_run_id="sess_tmp_1",
                ),
                LLMCallRecord(
                    purpose="session_collate",
                    model="claude-haiku-5.5",
                    attempt=1,
                    prompt_version=1,
                    credits_used=0.11,
                    billing_unit="credit",
                    mcp_tool_calls=2,
                    backend="kiro",
                    execution_mode="harness_cli",
                    effort="low",
                    latency_ms=2500,
                    status="ok",
                ),
            ],
            scope="turn",
            repo_id=repo_id,
        )
        await record_llm_runs(
            db,
            [
                LLMCallRecord(
                    purpose="repo_synthesis",
                    model="gemini-2.5-flash",
                    attempt=1,
                    prompt_version=1,
                    input_tokens=4000,
                    output_tokens=1000,
                    mcp_tool_calls=3,
                    backend="gemini",
                    execution_mode="api",
                    latency_ms=1800,
                    status="ok",
                ),
            ],
            scope="repo",
            repo_id=repo_id,
        )

    async with session_scope() as db:
        rows = (await db.execute(select(AnalysisLLMRun).order_by(AnalysisLLMRun.id))).scalars().all()
        assert len(rows) == 3
        assert rows[0].backend == "kiro" and rows[0].credits_used == pytest.approx(0.05)
        assert rows[2].backend == "gemini" and rows[2].execution_mode == "api"
        assert rows[2].estimated_cost_usd is not None and rows[2].estimated_cost_usd > 0

        summary = await summarize_analysis_usage(db, repo_id=repo_id)
        assert summary["total_calls"] == 3
        assert summary["ok_calls"] == 3
        assert summary["total_credits"] == pytest.approx(0.16, abs=1e-4)
        assert summary["total_input_tokens"] == 4000
        assert summary["total_output_tokens"] == 1000
        assert summary["total_mcp_tool_calls"] == 5
        assert "turn" in summary["by_scope"]
        assert "repo" in summary["by_scope"]
