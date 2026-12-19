"""Integration tests for Tier 2 cross-session repository synthesis, DB-grounded evidence, API, and CLI."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from cli.kiro import commands as kiro_commands
from server.app.config import settings
from server.app.db import session_scope
from server.app.jobs.handlers import dispatch
from server.app.llm.client import RawLLMResponse, set_llm_client
from server.app.models import Repo, RepoSuggestion, TurnFinding

FIXTURE_DIR = Path(__file__).parents[1] / "fixtures" / "kiro" / "sess_demo_001"


def _payload(session_id: str, lines: list[str]) -> dict[str, Any]:
    meta = json.loads((FIXTURE_DIR / "session.json").read_text(encoding="utf-8"))
    return {
        "schema_version": 1,
        "agent": "kiro-v3",
        "capture_mode": "full",
        "repo": {
            "owner": "acme",
            "name": "synth-repo",
            "remote_url": "https://github.com/acme/synth-repo.git",
            "default_branch": "main",
        },
        "session": {
            "session_id": session_id,
            "schema_version": meta["schemaVersion"],
            "title": f"Session {session_id}",
            "agent_mode": "vibe",
            "model_id": "claude-haiku-5.5",
            "workspace_paths": ["/tmp/synth-repo"],
            "created_at": meta["createdAt"],
            "last_modified_at": meta["lastModifiedAt"],
            "status": "idle",
            "description": "",
        },
        "turn_index": 1,
        "lines": lines,
        "sub_executions": {},
        "workspace_snapshot": {
            "steering": [
                {"path": ".kiro/steering/api-standards.md", "inclusion": "always", "text": "Use retry_http."}
            ],
            "skills": [{"name": "db-migrate", "description": "Run alembic migrations safely"}],
            "mcp_servers": [{"name": "jira"}],
            "specs": [],
        },
        "redactions": {},
    }


@pytest.mark.asyncio
async def test_cross_session_repo_synthesis_grounds_evidence_and_preserves_accepted(client, monkeypatch, capsys):
    monkeypatch.setattr(settings, "DEV_VIEWER_LOGIN", "local-dev")
    monkeypatch.setattr(settings, "ANALYSIS_ENABLED", True)
    monkeypatch.setattr(settings, "LLM_MAX_CALLS_PER_DAY", 50)

    t1_lines = (FIXTURE_DIR / "messages.jsonl").read_text(encoding="utf-8").splitlines()[:23]

    # Step 1: Ingest 3 sessions in the same repository
    turn_ids: list[int] = []
    for sid in ("sess_s1", "sess_s2", "sess_s3"):
        r = await client.post(
            "/v1/ingest/turn",
            content=json.dumps(_payload(sid, t1_lines)).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert r.status_code == 202
        turn_ids.append(int(r.json()["turn_id"]))

    # Run Tier 0 + Tier 1 on all 3 sessions with a fake per-turn LLM
    class _PerTurnLLM:
        async def generate_json(self, **kwargs: Any) -> RawLLMResponse:
            return RawLLMResponse(
                text=json.dumps({
                    "findings": [
                        {
                            "kind": "skill",
                            "type": "skill_unused",
                            "statement": "Use db-migrate skill when modifying schemas",
                            "rule_ref": "skill:db-migrate",
                            "quote": "Add retry handling to billing_client.py",
                        }
                    ],
                    "session_goal": "Update billing client",
                    "session_summary_update": "Skipped db-migrate skill.",
                    "established_decisions": [],
                    "open_requests": [],
                    "context_assessment": {
                        "useful_context": [],
                        "unhelpful_or_noisy_context": [".kiro/steering/api-standards.md"],
                        "overload_cause": "Always-loaded steering file unused on schema tasks",
                    },
                }),
                model="claude-haiku-5.5",
                input_tokens=80,
                output_tokens=50,
            )

    set_llm_client(_PerTurnLLM())
    try:
        for tid in turn_ids:
            res = await dispatch("analyze_turn", {"turn_id": tid})
            assert res["status"] == "done"

        async with session_scope() as db:
            findings = list((await db.execute(select(TurnFinding).order_by(TurnFinding.id))).scalars().all())
            skill_fids = [int(f.id) for f in findings if f.type == "skill_unused"]
            mcp_fids = [int(f.id) for f in findings if f.entity_key == "mcp:jira"]
            assert len(skill_fids) == 3
            assert len(mcp_fids) == 3

        # Step 2: Run ONE single cross-session repo synthesis pass
        captured_digest: list[str] = []

        class _SynthLLM:
            async def generate_json(self, *, user_prompt: str, **kwargs: Any) -> RawLLMResponse:
                captured_digest.append(user_prompt)
                return RawLLMResponse(
                    text=json.dumps({
                        "executive_summary": (
                            "Across 3 sessions, Jira MCP failures and skipping the db-migrate skill "
                            "were the top recurring pain points."
                        ),
                        "pain_points": [
                            {
                                "category": "skill_gaps",
                                "title": "db-migrate skill repeatedly skipped",
                                "impact_summary": "Skipped in all 3 sessions; add trigger keywords.",
                                "sessions_affected": 3,
                                "evidence_finding_ids": [*skill_fids, 999999],  # invalid ID 999999 must be stripped!
                            },
                            {
                                "category": "command_failures",
                                "title": "Jira MCP errors recurring across sessions",
                                "impact_summary": "Repeatedly fails with 503.",
                                "sessions_affected": 3,
                                "evidence_finding_ids": mcp_fids,
                            },
                        ],
                        "context_health": {
                            "summary": "api-standards.md is always-loaded even on non-API tasks.",
                            "overload_sessions_count": 2,
                            "noisy_steering_files": [".kiro/steering/api-standards.md"],
                            "recommendations": ["Change api-standards.md to inclusion: fileMatch"],
                        },
                        "suggestions": [
                            {
                                "kind": "skill",
                                "title": "Clarify db-migrate trigger description",
                                "statement": "Add migration keywords to db-migrate SKILL.md frontmatter",
                                "target_path": ".kiro/skills/db-migrate/SKILL.md",
                                "draft_content": "---\nname: db-migrate\ndescription: Run alembic migrations\n---",
                                "entity_key": None,
                                "evidence_finding_ids": skill_fids,
                            },
                            {
                                "kind": "steering",
                                "title": "Ungrounded hallucinated suggestion",
                                "statement": "This has no valid finding IDs and must be dropped",
                                "target_path": ".kiro/steering/fake.md",
                                "draft_content": "# fake",
                                "entity_key": None,
                                "evidence_finding_ids": [999999],  # zero valid IDs -> dropped!
                            },
                        ],
                    }),
                    model="claude-haiku-5.5",
                    input_tokens=400,
                    output_tokens=200,
                )

        set_llm_client(_SynthLLM())
        resp = await client.post(
            "/api/local/kiro/repos/acme/synth-repo/synthesize",
            json={"window_sessions": 30, "run_inline": True},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "done"
        assert body["suggestions_upserted"] == 1  # ungrounded suggestion dropped!
        assert len(captured_digest) == 1
        assert "3 sessions" in captured_digest[0]
        assert "Always-loaded steering file unused on schema tasks" in captured_digest[0]

        insight = body["insight"]
        assert "Jira MCP" in insight["executive_summary"]
        assert len(insight["pain_points"]) == 2
        # Invalid finding ID 999999 stripped; 3 real evidence entries kept with real sessions_affected
        pp0 = insight["pain_points"][0]
        assert pp0["sessions_affected"] == 3
        assert len(pp0["evidence"]) == 3
        assert all(ev["finding_id"] != 999999 for ev in pp0["evidence"])
        assert insight["context_health"]["noisy_steering_files"] == [".kiro/steering/api-standards.md"]

        # Step 3: Verify GET /repos/acme/synth-repo exposes latest_insight & GET /insights returns history
        detail = (await client.get("/api/local/kiro/repos/acme/synth-repo")).json()
        assert detail["latest_insight"]["id"] == insight["id"]
        ins_list = (await client.get("/api/local/kiro/repos/acme/synth-repo/insights")).json()
        assert len(ins_list["insights"]) == 1

        # Step 4: Mark synthesized suggestion accepted, re-synthesize, verify accepted status is preserved
        synth_sugg = next(s for s in detail["suggestions"] if s["fingerprint"].startswith("synth:"))
        acc = await client.post(f"/api/local/kiro/suggestions/{synth_sugg['id']}/status", json={"status": "accepted"})
        assert acc.status_code == 200

        resp2 = await client.post(
            "/api/local/kiro/repos/acme/synth-repo/synthesize",
            json={"window_sessions": 30, "run_inline": True},
        )
        assert resp2.status_code == 200
        async with session_scope() as db:
            refreshed = await db.get(RepoSuggestion, synth_sugg["id"])
            assert refreshed is not None and refreshed.status == "accepted"

        # Step 5: Verify background job dispatch path + strict Tier 2 barrier
        queued_resp = await client.post(
            "/api/local/kiro/repos/acme/synth-repo/synthesize",
            json={"window_sessions": 30, "run_inline": False},
        )
        assert queued_resp.status_code == 200
        assert queued_resp.json()["status"] == "queued"
        async with session_scope() as db:
            from server.app.models import Job

            repo_row = (await db.execute(select(Repo).where(Repo.name == "synth-repo"))).scalar_one()
            repo_row_id = int(repo_row.id)

        # Pending collate_session jobs exist -> Tier 3 MUST defer instead of running early!
        deferred_res = await dispatch("synthesize_repo", {"repo_id": repo_row_id, "window_sessions": 30})
        assert deferred_res["status"] == "deferred"

        # Once Tier 2 collations finish, Tier 3 runs cleanly
        async with session_scope() as db:
            from server.app.models import Job

            for j in (await db.execute(select(Job).where(Job.type == "collate_session"))).scalars().all():
                j.status = "done"
                j.dedupe_key = None
        job_res = await dispatch("synthesize_repo", {"repo_id": repo_row_id, "window_sessions": 30})
        assert job_res["status"] == "done"

        # Step 6: Verify CLI `unpack kiro insights` rendering
        monkeypatch.setattr(kiro_commands, "_api_get_json", lambda *a, **kw: ins_list)
        rc = kiro_commands._cmd_insights(
            argparse.Namespace(repo="acme/synth-repo", server="http://localhost:8000", token=None, json=False)
        )
        assert rc == 0
        out = capsys.readouterr().out
        assert "=== Repo Insights: acme/synth-repo ===" in out
        assert "db-migrate skill repeatedly skipped" in out
    finally:
        set_llm_client(None)
