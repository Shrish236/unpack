"""Integration tests for Local Kiro read API, suggestion status actions, CLI suggestions, and end-to-end flow."""

from __future__ import annotations

import argparse
import gzip
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from cli.kiro import commands as kiro_commands
from cli.kiro.watcher import KiroWatcherConfig, sync_once
from server.app.config import settings
from server.app.db import session_scope
from server.app.llm.client import RawLLMResponse
from server.app.pipeline.turn_analysis import analyze_turn_in_session

FIXTURE_DIR = Path(__file__).parents[1] / "fixtures" / "kiro" / "sess_demo_001"


class _FakeKiroLLM:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    async def complete(self, prompt: str, **kwargs: Any) -> RawLLMResponse:
        return RawLLMResponse(
            text=json.dumps(self._payload),
            model="kiro-cli/auto",
            input_tokens=100,
            output_tokens=60,
        )


def _setup_fake_repo_and_kiro_home(tmp_path: Path, *, repo_name: str, session_id: str) -> tuple[Path, Path]:
    repo_dir = tmp_path / repo_name
    repo_dir.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=repo_dir, check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", f"https://github.com/acme/{repo_name}.git"],
        cwd=repo_dir,
        check=True,
    )
    steering_dir = repo_dir / ".kiro" / "steering"
    steering_dir.mkdir(parents=True)
    (steering_dir / "api-standards.md").write_text(
        "---\ninclusion: always\n---\nAlways use retry_http instead of raw requests.\n",
        encoding="utf-8",
    )

    kiro_home = tmp_path / ".kiro"
    sess_dir = kiro_home / "sessions" / "ws_hash_01" / session_id
    (sess_dir / "sub-executions").mkdir(parents=True)
    meta = json.loads((FIXTURE_DIR / "session.json").read_text(encoding="utf-8"))
    meta["id"] = session_id
    meta["workspacePaths"] = [str(repo_dir)]
    (sess_dir / "session.json").write_text(json.dumps(meta), encoding="utf-8")
    (sess_dir / "messages.jsonl").write_text(
        (FIXTURE_DIR / "messages.jsonl").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (sess_dir / "sub-executions" / "sub_review_01.jsonl").write_text(
        (FIXTURE_DIR / "sub-executions" / "sub_review_01.jsonl").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    return kiro_home, repo_dir


@pytest.mark.asyncio
async def test_local_kiro_end_to_end_watcher_ingest_analyze_read_and_status(client, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(settings, "DEV_VIEWER_LOGIN", "local-dev")
    monkeypatch.setattr(settings, "ANALYSIS_ENABLED", True)

    kiro_home, _repo_dir = _setup_fake_repo_and_kiro_home(
        tmp_path, repo_name="payments-api", session_id="sess_e2e_001"
    )
    state_dir = tmp_path / "state"

    # Step 1: Run the passive CLI watcher in dry-run to capture scrubbed turn payloads from ~/.kiro/sessions.
    cfg = KiroWatcherConfig(
        server_url="http://localhost:8000",
        token=None,
        poll_seconds=1.0,
        kiro_dir=kiro_home,
        state_dir=state_dir,
    )
    report = sync_once(cfg, dry_run=True)
    assert report.sessions_scanned == 1
    assert len(report.dry_run_payloads) == 3

    # Step 2: Post captured turns to POST /v1/ingest/turn.
    ingested_turn_ids: list[int] = []
    for payload in report.dry_run_payloads:
        gz = gzip.compress(json.dumps(payload).encode("utf-8"))
        resp = await client.post(
            "/v1/ingest/turn",
            content=gz,
            headers={"Content-Type": "application/json", "Content-Encoding": "gzip"},
        )
        assert resp.status_code == 202
        ingested_turn_ids.append(int(resp.json()["turn_id"]))

    # Step 3: Run Tier 1 -> Tier 2 -> Tier 3 with a fake LLMClient returning grounded outputs.
    from server.app.llm.client import RawLLMResponse
    from server.app.pipeline.repo_synthesis import synthesize_repo_in_session
    from server.app.pipeline.session_collation import collate_session_in_session

    class _Full3TierFake:
        async def generate_json(self, *, response_schema, user_prompt, **_kw):
            import re

            if response_schema.__name__ == "LLMTurnAnalysisOutput":
                return RawLLMResponse(
                    text=json.dumps({
                        "turn_evaluation": {
                            "goal_summary": "Add retry handling to billing_client.py",
                            "outcome_achieved": "Used retry_http after user redirect",
                            "alignment": "partial",
                            "deviation_reason": "Tried installing tenacity first",
                            "efficiency": "minor_waste",
                            "steering_missed_or_ignored": [".kiro/steering/api-standards.md"],
                        },
                        "findings": [
                            {
                                "kind": "behaviour",
                                "type": "correction",
                                "statement": "Always use retry_http instead of installing tenacity.",
                                "quote": "Do not add new dependencies; use retry_http",
                                "rule_ref": ".kiro/steering/api-standards.md",
                            }
                        ],
                        "session_goal": "Add payment retry logic",
                        "session_summary_update": "Developer redirected agent to use retry_http.",
                    }),
                    model="claude-haiku-4.5",
                )
            if response_schema.__name__ == "SessionCollationOutput":
                m = re.search(r"\[F#(\d+)\]", user_prompt)
                fid = int(m.group(1)) if m else 1
                return RawLLMResponse(
                    text=json.dumps({
                        "outcome": "course_corrected",
                        "initial_goal": "Add retry handling",
                        "final_outcome_achieved": "Implemented with retry_http",
                        "session_summary": "Agent attempted tenacity before redirect to retry_http.",
                        "path_assessment": "Detoured briefly, then aligned.",
                        "collated_findings": [
                            {
                                "kind": "behaviour",
                                "title": "Use retry_http",
                                "statement": "Use retry_http from app/http.py.",
                                "evidence_finding_ids": [fid],
                            }
                        ],
                    }),
                    model="claude-haiku-4.5",
                )
            m = re.search(r"F#(\d+)", user_prompt)
            fid = int(m.group(1)) if m else 1
            return RawLLMResponse(
                text=json.dumps({
                    "executive_summary": "Reinforce retry_http in existing api-standards steering.",
                    "pain_points": [
                        {
                            "category": "steering_gaps",
                            "title": "Reinforce retry_http rule",
                            "impact_summary": "Prevents dependency install detours.",
                            "sessions_affected": 1,
                            "evidence_finding_ids": [fid],
                        }
                    ],
                    "context_health": {"summary": "Healthy."},
                    "suggestions": [
                        {
                            "kind": "steering",
                            "action": "edit_existing",
                            "priority": "must_do",
                            "title": "Clarify retry_http in api-standards.md",
                            "statement": "Always use retry_http instead of adding new dependencies.",
                            "target_path": ".kiro/steering/api-standards.md",
                            "draft_content": "- Always use retry_http from app/http.py; never install tenacity.",
                            "evidence_finding_ids": [fid],
                        }
                    ],
                }),
                model="claude-haiku-4.5",
            )

    from sqlalchemy import select

    from server.app.models import AgentSession

    llm = _Full3TierFake()
    async with session_scope() as db:
        for tid in ingested_turn_ids:
            await analyze_turn_in_session(db, tid, llm_client=llm)
        sess_row = (await db.execute(select(AgentSession))).scalar_one()
        await collate_session_in_session(db, int(sess_row.id), llm_client=llm, auto_trigger_repo=False)
        await synthesize_repo_in_session(db, int(sess_row.repo_id), llm_client=llm)

    # Step 4: Read GET /api/local/kiro/repos
    repos_resp = await client.get("/api/local/kiro/repos")
    assert repos_resp.status_code == 200
    repos = repos_resp.json()["repos"]
    assert len(repos) == 1
    assert repos[0]["full_name"] == "acme/payments-api"
    assert repos[0]["sessions_count"] == 1
    assert repos[0]["turns_count"] == 3
    assert repos[0]["open_suggestions"] >= 1

    # Step 5: Read GET /api/local/kiro/repos/acme/payments-api
    detail_resp = await client.get("/api/local/kiro/repos/acme/payments-api")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["summary"]["sessions_count"] == 1
    assert detail["summary"]["turns_count"] == 3
    assert detail["summary"]["total_credits"] > 0
    assert detail["summary"]["total_tool_calls"] >= 2
    assert detail["summary"]["tools"]
    assert all(t["name"] != "unknown" for t in detail["summary"]["tools"])
    assert detail["summary"]["workspace_snapshot"] is not None
    assert len(detail["summary"]["workspace_snapshot"]["steering"]) == 1
    assert len(detail["sessions"]) == 1
    assert len(detail["suggestions"]) >= 1

    first_sugg = detail["suggestions"][0]
    assert first_sugg["status"] == "open"
    assert first_sugg["action"] == "edit_existing"
    assert first_sugg["priority"] == "must_do"
    assert first_sugg["draft_content"]

    # Step 6: Read GET /api/local/kiro/sessions/{id} and by external_session_id
    db_sess_id = detail["sessions"][0]["id"]
    for ref in (str(db_sess_id), "sess_e2e_001"):
        sresp = await client.get(f"/api/local/kiro/sessions/{ref}")
        assert sresp.status_code == 200
        sbody = sresp.json()
        assert sbody["session"]["external_session_id"] == "sess_e2e_001"
        assert len(sbody["turns"]) == 3
        assert sbody["turns"][0]["turn_index"] == 1
        assert len(sbody["turns"][0]["findings"]) >= 1

    # Step 7: Test CLI `unpack kiro suggestions` formatting using the live API responses.
    route_map = {
        "/api/local/kiro/repos": repos_resp.json(),
        "/api/local/kiro/repos/acme/payments-api": detail,
    }
    monkeypatch.setattr(
        kiro_commands,
        "_api_get_json",
        lambda server_url, path, token=None, timeout_s=15.0: route_map[path],
    )
    rc = kiro_commands._cmd_suggestions(
        argparse.Namespace(
            repo="acme/payments-api",
            server="http://localhost:8000",
            token=None,
            all=False,
            no_drafts=False,
            json=False,
        )
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "=== acme/payments-api ===" in out
    assert "--- draft ---" in out

    # Step 8: Update suggestion status accepted -> dismissed -> open
    sugg_id = first_sugg["id"]
    acc = await client.post(f"/api/local/kiro/suggestions/{sugg_id}/status", json={"status": "accepted"})
    assert acc.status_code == 200
    assert acc.json()["suggestion"]["status"] == "accepted"

    after_accept = (await client.get("/api/local/kiro/repos")).json()["repos"][0]
    assert after_accept["open_suggestions"] == repos[0]["open_suggestions"] - 1

    reopen = await client.post(f"/api/local/kiro/suggestions/{sugg_id}/status", json={"status": "open"})
    assert reopen.status_code == 200
    assert reopen.json()["suggestion"]["status"] == "open"

    missing = await client.post("/api/local/kiro/suggestions/999999/status", json={"status": "dismissed"})
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_local_kiro_api_requires_auth_on_remote_server(client, monkeypatch):
    monkeypatch.setattr(settings, "DEV_VIEWER_LOGIN", "")
    monkeypatch.setattr(settings, "UNPACK_BASE_URL", "https://unpack.example.com")

    resp = await client.get("/api/local/kiro/repos")
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_local_kiro_refresh_server_reparse_and_full_cli_reset(client, tmp_path, monkeypatch, capsys):
    from sqlalchemy import select

    from cli.kiro.watcher import StateStore
    from server.app.models import AgentSession, Job, RepoInsight, RepoSuggestion, Turn

    monkeypatch.setattr(settings, "DEV_VIEWER_LOGIN", "local-dev")
    monkeypatch.setattr(settings, "ANALYSIS_ENABLED", True)

    kiro_home, _repo_dir = _setup_fake_repo_and_kiro_home(
        tmp_path, repo_name="refresh-api", session_id="sess_refresh_001"
    )
    state_dir = tmp_path / "state"
    cfg = KiroWatcherConfig(
        server_url="http://localhost:8000",
        token=None,
        poll_seconds=1.0,
        kiro_dir=kiro_home,
        state_dir=state_dir,
    )
    report = sync_once(cfg, dry_run=True)
    assert len(report.dry_run_payloads) == 3

    for payload in report.dry_run_payloads:
        gz = gzip.compress(json.dumps(payload).encode("utf-8"))
        resp = await client.post(
            "/v1/ingest/turn",
            content=gz,
            headers={"Content-Type": "application/json", "Content-Encoding": "gzip"},
        )
        assert resp.status_code == 202

    # Simulate an older DB state: stale running_state, empty tier0_signals, 1 open + 1 accepted suggestion, 1 insight.
    async with session_scope() as db:
        sess = (await db.execute(select(AgentSession))).scalar_one()
        sess.running_state = {"goal": "stale old goal"}
        turns = list((await db.execute(select(Turn).order_by(Turn.turn_index))).scalars().all())
        for t in turns:
            t.tier0_signals = {}
            t.status = "done"
            t.analysis_model = "old-model"
            t.analysis_error = "GEMINI_API_KEY is not set"
        db.add(
            RepoSuggestion(
                repo_id=sess.repo_id,
                fingerprint="stale-open-fp",
                kind="friction",
                title="Stale open friction",
                statement="Old noisy 1-off grep failure",
                status="open",
            )
        )
        db.add(
            RepoSuggestion(
                repo_id=sess.repo_id,
                fingerprint="kept-accepted-fp",
                kind="steering",
                title="Accepted steering rule",
                statement="Developer already accepted this rule",
                status="accepted",
            )
        )
        db.add(
            RepoInsight(
                repo_id=sess.repo_id,
                executive_summary="Old insight",
                status="done",
            )
        )

    # 1) Server-only refresh: re-parses stored transcripts, clears open suggestion & insight, preserves accepted,
    # resets running_state, and queues analyze_turn (T1 < T2 < T3) strictly before synthesize_repo.
    ref_resp = await client.post(
        "/api/local/kiro/refresh",
        json={
            "owner": "acme",
            "name": "refresh-api",
            "purge_sessions": False,
            "reparse_transcripts": True,
            "reset_suggestions": True,
            "include_synthesis": True,
        },
    )
    assert ref_resp.status_code == 200
    body = ref_resp.json()
    assert body["mode"] == "reparse_and_reanalyze"
    assert body["turns_reparsed"] == 3
    assert body["turns_queued"] == 3
    assert body["suggestions_cleared"] == 1
    assert body["insights_cleared"] == 1
    assert body["synthesis_jobs_queued"] == 0  # strict ordering: Tier 3 triggers only after Tier 1 & Tier 2 complete

    async with session_scope() as db:
        sess = (await db.execute(select(AgentSession))).scalar_one()
        assert sess.running_state == {}
        turns = list((await db.execute(select(Turn).order_by(Turn.turn_index))).scalars().all())
        assert all(t.status == "queued" and t.analysis_error is None and t.analysis_model is None for t in turns)
        assert any(t.tier0_signals.get("total_tool_calls", 0) > 0 for t in turns)

        remaining_suggs = list((await db.execute(select(RepoSuggestion))).scalars().all())
        assert len(remaining_suggs) == 1
        assert remaining_suggs[0].status == "accepted"

        queued_jobs = list(
            (await db.execute(select(Job).where(Job.status == "queued").order_by(Job.run_after))).scalars().all()
        )
        kiro_jobs = [j for j in queued_jobs if j.type in ("analyze_turn", "synthesize_repo")]
        assert [j.type for j in kiro_jobs] == ["analyze_turn", "analyze_turn", "analyze_turn"]
        assert [j.payload["turn_id"] for j in kiro_jobs[:3]] == [t.id for t in turns]

    # 2) Full purge refresh via API clears AgentSession & Turns (and preserves accepted unless reset_all_suggestions=True).
    purge_resp = await client.post(
        "/api/local/kiro/refresh",
        json={"owner": "acme", "name": "refresh-api", "purge_sessions": True, "reset_all_suggestions": True},
    )
    assert purge_resp.status_code == 200
    assert purge_resp.json()["sessions_cleared"] == 1
    assert purge_resp.json()["suggestions_cleared"] == 1

    async with session_scope() as db:
        assert (await db.execute(select(AgentSession))).scalars().all() == []
        assert (await db.execute(select(Turn))).scalars().all() == []

    # 3) CLI `unpack kiro refresh` resets local StateStore cursor, re-syncs all 3 turns from Turn 1, and queues synthesis.
    StateStore(state_dir).save(
        {
            "version": 1,
            "sessions": {
                "sess_refresh_001": {
                    "byte_offset": 99999,
                    "next_turn_index": 99,
                    "snapshot_sent": True,
                    "repo": "acme/refresh-api",
                }
            },
        }
    )
    posted_api: list[tuple[str, dict[str, Any]]] = []
    uploaded_turns: list[int] = []

    def _fake_api_post(server_url: str, path: str, body: dict[str, Any], token=None, timeout_s=120.0) -> dict[str, Any]:
        posted_api.append((path, body))
        if path == "/api/local/kiro/refresh":
            return {"mode": "purge", "sessions_cleared": 1, "suggestions_cleared": 0, "insights_cleared": 0}
        return {"status": "queued", "job_id": 42}

    monkeypatch.setattr(kiro_commands, "_api_post_json", _fake_api_post)
    monkeypatch.setattr(
        "cli.kiro.watcher.send_turn_payload",
        lambda url, payload, token=None, timeout_s=15.0: (
            uploaded_turns.append(int(payload["turn_index"])) or {"status": "queued"}
        ),
    )

    rc = kiro_commands._cmd_refresh(
        argparse.Namespace(
            repo="acme/refresh-api",
            server_only=False,
            no_synthesize=False,
            hard=False,
            window=30,
            server="http://localhost:8000",
            token=None,
            kiro_dir=str(kiro_home),
            state_dir=str(state_dir),
            json=False,
        )
    )
    assert rc == 0
    assert uploaded_turns == [1, 2, 3]
    assert len(posted_api) == 1
    assert posted_api[0][0] == "/api/local/kiro/refresh"
    assert posted_api[0][1]["purge_sessions"] is True
    out = capsys.readouterr().out
    assert "turns_sent=3" in out

    # 4) CLI `unpack kiro sync --reset` resets cursor and re-uploads from Turn 1 again.
    uploaded_turns.clear()
    rc_sync = kiro_commands._cmd_sync(
        argparse.Namespace(
            reset=True,
            repo="acme/refresh-api",
            dry_run=False,
            json=False,
            server="http://localhost:8000",
            token=None,
            kiro_dir=str(kiro_home),
            state_dir=str(state_dir),
        )
    )
    assert rc_sync == 0
    assert uploaded_turns == [1, 2, 3]

