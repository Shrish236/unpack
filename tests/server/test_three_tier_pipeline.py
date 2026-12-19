"""End-to-end Postgres integration tests for the automatic 3-tier pipeline:

Tier 1 (turn analysis, no MCP) -> debounced Tier 2 (session collation, with MCP)
-> throttled Tier 3 (insights-first repo synthesis, with MCP) + universal usage ledger.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from server.app.config import settings
from server.app.db import session_scope
from server.app.jobs.handlers import dispatch
from server.app.llm.agent_config import MCPScope
from server.app.llm.client import RawLLMResponse, set_llm_client
from server.app.models import (
    AgentSession,
    AnalysisLLMRun,
    Job,
    RepoInsight,
    SessionInsight,
    TurnFinding,
)

FIXTURE_DIR = Path(__file__).parents[1] / "fixtures" / "kiro" / "sess_demo_001"


def _turn_payload(session_id: str, turn_index: int, lines: list[str], sub_execs: dict[str, list[str]] | None = None):
    meta = json.loads((FIXTURE_DIR / "session.json").read_text(encoding="utf-8"))
    meta["id"] = session_id
    return {
        "schema_version": 1,
        "agent": "kiro-v3",
        "capture_mode": "full",
        "repo": {"owner": "acme", "name": "three-tier", "default_branch": "main"},
        "session": {
            "session_id": session_id,
            "schema_version": meta["schemaVersion"],
            "title": meta["title"],
            "agent_mode": meta["agentMode"],
            "model_id": meta["modelId"],
            "workspace_paths": meta["workspacePaths"],
            "created_at": meta["createdAt"],
            "last_modified_at": meta["lastModifiedAt"],
            "status": meta["status"],
            "description": meta["description"],
        },
        "turn_index": turn_index,
        "lines": lines,
        "sub_executions": sub_execs or {},
        "workspace_snapshot": {
            "steering": [{"path": ".kiro/steering/api-standards.md", "inclusion": "always", "text": "Use retry_http."}],
            "skills": [{"name": "db-migrate", "description": "Run alembic check"}],
            "mcp_servers": [{"name": "jira"}],
            "specs": [],
        },
    }


@pytest.mark.asyncio
async def test_automatic_three_tier_pipeline_mcp_scoping_and_usage_ledger(client, monkeypatch):
    monkeypatch.setattr(settings, "DEV_VIEWER_LOGIN", "local-dev")
    monkeypatch.setattr(settings, "ANALYSIS_ENABLED", True)
    monkeypatch.setattr(settings, "SESSION_COLLATE_DEBOUNCE_SECONDS", 120)
    monkeypatch.setattr(settings, "REPO_SYNTHESIS_MIN_NEW_SESSIONS", 3)

    all_lines = (FIXTURE_DIR / "messages.jsonl").read_text(encoding="utf-8").splitlines()
    sub_lines = (FIXTURE_DIR / "sub-executions" / "sub_review_01.jsonl").read_text(encoding="utf-8").splitlines()
    t1_lines = all_lines[:23]
    t2_lines = all_lines[23:36]

    calls_seen: list[dict[str, Any]] = []

    class _ThreeTierFakeLLM:
        async def generate_json(
            self,
            *,
            model,
            system_prompt,
            user_prompt,
            response_schema,
            temperature,
            max_output_tokens,
            timeout_s,
            mcp_scope=None,
        ):
            calls_seen.append(
                {
                    "schema": response_schema.__name__,
                    "mcp_scope": mcp_scope,
                    "user_prompt": user_prompt,
                }
            )
            if response_schema.__name__ == "LLMTurnAnalysisOutput":
                return RawLLMResponse(
                    text=json.dumps(
                        {
                            "findings": [
                                {
                                    "kind": "behaviour",
                                    "type": "correction",
                                    "statement": "Use retry_http instead of installing tenacity",
                                    "rule_ref": ".kiro/steering/api-standards.md",
                                    "quote": "Do not add new dependencies; use retry_http",
                                }
                            ],
                            "session_goal": "Add retry wrapper",
                            "session_summary_update": "User stopped tenacity install and requested retry_http.",
                            "established_decisions": ["Use retry_http"],
                            "open_requests": [],
                            "context_assessment": {"useful_context": [], "unhelpful_or_noisy_context": [], "overload_cause": ""},
                        }
                    ),
                    model="claude-haiku-5.5",
                    credits_used=0.05,
                    billing_unit="credit",
                    mcp_tool_calls=0,
                    backend="kiro",
                    execution_mode="harness_cli",
                    effort="low",
                )
            if response_schema.__name__ == "SessionCollationOutput":
                # Grab the first valid F#<id> from the prompt so grounding keeps it
                import re

                m = re.search(r"\[F#(\d+)\]", user_prompt)
                fid = int(m.group(1)) if m else 999999
                return RawLLMResponse(
                    text=json.dumps(
                        {
                            "outcome": "course_corrected",
                            "session_summary": "Agent tried installing tenacity before human redirected to retry_http.",
                            "path_assessment": "Detoured on Turn 1 trying to add dependency, recovered cleanly after redirect.",
                            "confusion_and_loops": [
                                {"turns": [1], "description": "Attempted pip install tenacity", "resolution": "Switched to retry_http"}
                            ],
                            "human_guidance_summary": "Developer intervened once to block dependency install.",
                            "skills_assessment": {"skills_used": [], "skills_missed": ["db-migrate"], "notes": "Skipped db-migrate skill."},
                            "steering_assessment": {
                                "steering_effective": [".kiro/steering/api-standards.md"],
                                "steering_ignored_or_noisy": [],
                                "notes": "Followed after reminder.",
                            },
                            "context_verdict": {"helped": True, "issues": [], "summary": "Context stayed healthy."},
                            "collated_findings": [
                                {
                                    "kind": "behaviour",
                                    "title": "Reuse retry_http helper",
                                    "statement": "Always use retry_http instead of adding new HTTP retry deps",
                                    "evidence_finding_ids": [fid, 888888],
                                }
                            ],
                        }
                    ),
                    model="claude-haiku-5.5",
                    credits_used=0.09,
                    billing_unit="credit",
                    mcp_tool_calls=2,
                    backend="kiro",
                    execution_mode="harness_cli",
                    effort="low",
                )
            # RepoSynthesisOutput
            import re

            m = re.search(r"F#(\d+)", user_prompt)
            fid = int(m.group(1)) if m else 999999
            return RawLLMResponse(
                text=json.dumps(
                    {
                        "executive_summary": "Agents repeatedly attempt new HTTP deps instead of reusing retry_http.",
                        "pain_points": [
                            {
                                "category": "repeated_corrections",
                                "title": "Reinforce retry_http rule",
                                "impact_summary": "Avoids dependency installs and human redirects.",
                                "sessions_affected": 1,
                                "evidence_finding_ids": [fid],
                            }
                        ],
                        "context_health": {
                            "summary": "Healthy context usage.",
                            "overload_sessions_count": 0,
                            "noisy_steering_files": [],
                            "recommendations": [],
                        },
                        "suggestions": [
                            {
                                "kind": "steering",
                                "title": "Mandate retry_http in steering",
                                "statement": "Always use retry_http; never install tenacity.",
                                "target_path": ".kiro/steering/api-standards.md",
                                "draft_content": "Always use retry_http.",
                                "evidence_finding_ids": [fid],
                            }
                        ],
                    }
                ),
                model="claude-haiku-5.5",
                credits_used=0.14,
                billing_unit="credit",
                mcp_tool_calls=3,
                backend="kiro",
                execution_mode="harness_cli",
                effort="low",
            )

    set_llm_client(_ThreeTierFakeLLM())
    try:
        # 1) Ingest Turn 1 & Turn 2 of one session
        r1 = await client.post("/v1/ingest/turn", json=_turn_payload("sess_3tier_1", 1, t1_lines, {"sub_review_01": sub_lines}))
        assert r1.status_code == 202
        t1_id = r1.json()["turn_id"]
        sess_id = r1.json()["session_id"]

        r2 = await client.post("/v1/ingest/turn", json=_turn_payload("sess_3tier_1", 2, t2_lines))
        assert r2.status_code == 202
        t2_id = r2.json()["turn_id"]

        # 2) Run Tier 1 on Turn 1 & Turn 2 -> NO MCP passed; debounced collate_session job deduplicated to 1 job!
        res_t1 = await dispatch("analyze_turn", {"turn_id": t1_id})
        assert res_t1["status"] == "done"
        assert res_t1["collate_job_id"] is not None

        res_t2 = await dispatch("analyze_turn", {"turn_id": t2_id})
        assert res_t2["status"] == "done"

        async with session_scope() as db:
            collate_jobs = (
                await db.execute(select(Job).where(Job.type == "collate_session", Job.status == "queued"))
            ).scalars().all()
            assert len(collate_jobs) == 1  # debounced into a single session collation job!
            assert collate_jobs[0].payload["session_id"] == sess_id

        # Tier 1 calls had mcp_scope=None
        t1_calls = [c for c in calls_seen if c["schema"] == "LLMTurnAnalysisOutput"]
        assert len(t1_calls) >= 1
        assert all(c["mcp_scope"] is None for c in t1_calls)

        # 3) Run Tier 2 `collate_session` -> receives MCPScope(repo_id, session_id) & auto-queues Tier 3 `synthesize_repo`!
        res_col = await dispatch("collate_session", {"session_id": sess_id})
        assert res_col["status"] == "done"
        assert res_col["insight"]["outcome"] == "course_corrected"
        assert res_col["repo_synthesis_job_id"] is not None  # first session auto-triggers repo synthesis!

        col_call = next(c for c in calls_seen if c["schema"] == "SessionCollationOutput")
        assert isinstance(col_call["mcp_scope"], MCPScope)
        assert col_call["mcp_scope"].session_id == sess_id
        assert f"session_id={sess_id}" in col_call["user_prompt"]

        async with session_scope() as db:
            si = (await db.execute(select(SessionInsight).where(SessionInsight.session_id == sess_id))).scalar_one()
            assert si.outcome == "course_corrected"
            # Invalid finding ID 888888 was stripped
            valid_fids = {int(f.id) for f in (await db.execute(select(TurnFinding))).scalars().all()}
            assert all(fid in valid_fids for fid in si.collated_findings[0]["evidence_finding_ids"])
            repo_id = int((await db.get(AgentSession, sess_id)).repo_id)

        # 4) Run Tier 3 `synthesize_repo` -> receives collated SessionInsight in prompt & MCPScope(repo_id, session_id=None)!
        res_syn = await dispatch("synthesize_repo", {"repo_id": repo_id, "window_sessions": 30})
        assert res_syn["status"] == "done"

        syn_call = next(c for c in calls_seen if c["schema"] == "RepoSynthesisOutput")
        assert isinstance(syn_call["mcp_scope"], MCPScope)
        assert syn_call["mcp_scope"].repo_id == repo_id
        assert syn_call["mcp_scope"].session_id is None
        assert f"repo_id={repo_id}" in syn_call["user_prompt"]
        assert f"session_id={sess_id}" in syn_call["user_prompt"]
        assert "COLLATED SESSION INSIGHTS" in syn_call["user_prompt"]
        assert "outcome=course_corrected" in syn_call["user_prompt"]

        # 5) Check universal usage ledger & API endpoints
        async with session_scope() as db:
            runs = (await db.execute(select(AnalysisLLMRun))).scalars().all()
            scopes = {r.scope for r in runs}
            assert {"turn", "session", "repo"} <= scopes
            assert (await db.execute(select(RepoInsight))).scalar_one().status == "done"

        usage_resp = await client.get("/api/local/kiro/usage?owner=acme&name=three-tier")
        assert usage_resp.status_code == 200
        u = usage_resp.json()["usage"]
        assert u["total_credits"] >= 0.28
        assert u["total_mcp_tool_calls"] == 5  # 2 in Tier 2 + 3 in Tier 3
        assert set(u["by_scope"].keys()) == {"turn", "session", "repo"}

        detail_resp = await client.get("/api/local/kiro/repos/acme/three-tier")
        assert detail_resp.status_code == 200
        d = detail_resp.json()
        assert d["summary"]["collated_sessions_count"] == 1
        assert d["analysis_usage"]["total_credits"] >= 0.28
        assert d["sessions"][0]["outcome"] == "course_corrected"

        sess_resp = await client.get(f"/api/local/kiro/sessions/{sess_id}")
        assert sess_resp.status_code == 200
        assert sess_resp.json()["session_insight"]["outcome"] == "course_corrected"
        assert sess_resp.json()["analysis_usage"]["total_calls"] >= 2
    finally:
        set_llm_client(None)
