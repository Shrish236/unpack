"""Postgres integration tests for POST /v1/ingest/turn, repo segregation, and idempotency."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest
from sqlalchemy import select

from server.app.config import settings
from server.app.db import session_scope
from server.app.models import AgentSession, Job, Repo, Turn
from server.app.storage.transcripts import TranscriptStore

FIXTURE_DIR = Path(__file__).parents[1] / "fixtures" / "kiro" / "sess_demo_001"


def _sample_turn_payload(
    *,
    owner: str = "acme",
    name: str = "payments-api",
    session_id: str = "sess_demo_001",
    turn_index: int = 1,
    capture_mode: str = "full",
) -> dict:
    meta = json.loads((FIXTURE_DIR / "session.json").read_text(encoding="utf-8"))
    meta["id"] = session_id
    lines = (FIXTURE_DIR / "messages.jsonl").read_text(encoding="utf-8").splitlines()
    # Grab turn 1 lines up through turn_end
    t1_lines = lines[:23]
    sub_lines = (FIXTURE_DIR / "sub-executions" / "sub_review_01.jsonl").read_text(encoding="utf-8").splitlines()
    return {
        "schema_version": 1,
        "agent": "kiro-v3",
        "capture_mode": capture_mode,
        "repo": {
            "owner": owner,
            "name": name,
            "remote_url": f"https://github.com/{owner}/{name}.git",
            "default_branch": "main",
        },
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
        "lines": t1_lines,
        "sub_executions": {"sub_review_01": sub_lines},
        "workspace_snapshot": {
            "steering": [{"path": ".kiro/steering/api-standards.md", "inclusion": "always", "text": "Use retry_http."}],
            "skills": [{"name": "db-migrate", "description": "Run alembic check"}],
            "mcp_servers": [{"name": "jira"}],
            "specs": [],
        },
        "redactions": {},
    }


@pytest.mark.asyncio
async def test_ingest_turn_local_auto_creates_repos_and_is_idempotent(client, monkeypatch):
    monkeypatch.setattr(settings, "DEV_VIEWER_LOGIN", "local-dev")

    p1 = _sample_turn_payload(owner="acme", name="payments-api", session_id="sess_1", turn_index=1)
    gz1 = gzip.compress(json.dumps(p1).encode("utf-8"))
    resp1 = await client.post(
        "/v1/ingest/turn",
        content=gz1,
        headers={"Content-Type": "application/json", "Content-Encoding": "gzip"},
    )
    assert resp1.status_code == 202
    body1 = resp1.json()
    assert body1["repo"] == "acme/payments-api"
    assert body1["deduplicated"] is False
    assert body1["should_run_llm"] is True

    # Replay exact same (session_id, turn_index) -> 200 deduplicated
    resp_dup = await client.post(
        "/v1/ingest/turn",
        content=gz1,
        headers={"Content-Type": "application/json", "Content-Encoding": "gzip"},
    )
    assert resp_dup.status_code == 200
    assert resp_dup.json()["deduplicated"] is True
    assert resp_dup.json()["turn_id"] == body1["turn_id"]

    # Second repo segregates cleanly into its own Repo + AgentSession
    p2 = _sample_turn_payload(owner="acme", name="billing-ui", session_id="sess_2", turn_index=1)
    resp2 = await client.post(
        "/v1/ingest/turn",
        content=json.dumps(p2).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    assert resp2.status_code == 202
    assert resp2.json()["repo"] == "acme/billing-ui"

    async with session_scope() as db:
        repos = (await db.execute(select(Repo).order_by(Repo.name))).scalars().all()
        assert [(r.owner, r.name) for r in repos] == [("acme", "billing-ui"), ("acme", "payments-api")]

        sessions = (await db.execute(select(AgentSession))).scalars().all()
        assert len(sessions) == 2

        turn = await db.get(Turn, body1["turn_id"])
        assert turn is not None
        assert turn.status == "queued"
        assert turn.credits == 0.42
        assert turn.tool_calls_count == 6
        assert turn.failed_tool_calls == 3
        assert turn.steering_loaded == [".kiro/steering/api-standards.md"]
        assert turn.transcript_uri is not None
        stored_bundle = TranscriptStore().read_turn(turn.transcript_uri)
        assert stored_bundle["session"]["session_id"] == "sess_1"

        jobs = (await db.execute(select(Job).where(Job.type == "analyze_turn"))).scalars().all()
        assert len(jobs) == 2


@pytest.mark.asyncio
async def test_ingest_turn_requires_token_on_non_local_server(client, monkeypatch):
    monkeypatch.setattr(settings, "DEV_VIEWER_LOGIN", "")
    monkeypatch.setattr(settings, "UNPACK_BASE_URL", "https://unpack.example.com")

    payload = _sample_turn_payload()
    resp = await client.post(
        "/v1/ingest/turn",
        content=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 401

    # Valid admin token succeeds
    resp_ok = await client.post(
        "/v1/ingest/turn",
        content=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {settings.ADMIN_TOKEN}",
        },
    )
    assert resp_ok.status_code == 202


@pytest.mark.asyncio
async def test_ingest_turn_strips_nul_bytes_and_refresh_all_repos_succeeds(client, monkeypatch):
    monkeypatch.setattr(settings, "DEV_VIEWER_LOGIN", "local-dev")

    payload = _sample_turn_payload(owner="acme", name="java-tools", session_id="sess_nul_01", turn_index=1)
    # Inject a literal NUL escape (\u0000) inside a JSONL line (as real bash output of binary files produces)
    # and an actual \x00 in the session title.
    payload["session"]["title"] = "Check java\x00 download"
    injected_lines = []
    for ln in payload["lines"]:
        obj = json.loads(ln)
        if obj.get("type") == "tool_result" or (
            isinstance(obj.get("payload"), dict) and obj["payload"].get("type") == "tool_result"
        ):
            target = obj["payload"] if isinstance(obj.get("payload"), dict) else obj
            target["output"] = "bin\x00output\x00done"
        injected_lines.append(json.dumps(obj))
    payload["lines"] = injected_lines

    resp = await client.post(
        "/v1/ingest/turn",
        content=gzip.compress(json.dumps(payload).encode("utf-8")),
        headers={"Content-Type": "application/json", "Content-Encoding": "gzip"},
    )
    assert resp.status_code == 202
    turn_id = resp.json()["turn_id"]

    async with session_scope() as db:
        turn = await db.get(Turn, turn_id)
        assert turn is not None
        assert "\x00" not in json.dumps(turn.parsed)
        assert "\x00" not in json.dumps(turn.tier0_signals)

    # All-repo refresh (reparse + purge) both succeed without 500
    ref_reparse = await client.post("/api/local/kiro/refresh", json={"purge_sessions": False})
    assert ref_reparse.status_code == 200
    assert ref_reparse.json()["turns_reparsed"] == 1

    ref_purge = await client.post("/api/local/kiro/refresh", json={"purge_sessions": True})
    assert ref_purge.status_code == 200
    assert ref_purge.json()["sessions_cleared"] == 1

