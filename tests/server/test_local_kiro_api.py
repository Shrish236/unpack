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
    monkeypatch.setattr(settings, "KIRO_ANALYSIS_ENABLED", True)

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

    # Step 3: Run turn analysis with a fake KiroCLIClient response containing a verbatim quote from Turn 1.
    llm = _FakeKiroLLM(
        {
            "summary": "Developer redirected agent to use retry_http.",
            "behaviour_findings": [
                {
                    "type": "redirect",
                    "statement": "Always use retry_http from app/http.py instead of raw requests.post.",
                    "quote": "Please use retry_http from app/http.py instead of raw requests.post",
                    "rule_ref": ".kiro/steering/api-standards.md",
                    "entity_key": "file:app/http.py",
                }
            ],
            "friction_findings": [],
            "running_state": {
                "goal": "Add payment retry logic",
                "decisions": ["Use retry_http from app/http.py"],
                "open_issues": [],
            },
        }
    )
    async with session_scope() as db:
        for tid in ingested_turn_ids:
            await analyze_turn_in_session(db, tid, llm_client=llm)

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
