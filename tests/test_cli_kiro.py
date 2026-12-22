"""Unit and integration tests for the passive Kiro V3 watcher, snapshotter, spool, and CLI."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from cli.kiro.install import install_watcher_service, uninstall_watcher_service
from cli.kiro.watcher import (
    KiroWatcherConfig,
    ProcessLock,
    inspect_session_dir,
    sync_once,
)
from cli.main import build_parser
from cli.transport import IngestError
from unpack_core.snapshot import capture_workspace_snapshot

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "kiro" / "sess_demo_001"


def _init_git_repo(path: Path, remote_url: str) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=path, check=True)
    subprocess.run(["git", "remote", "add", "origin", remote_url], cwd=path, check=True)
    return path


def _write_kiro_session(
    kiro_dir: Path,
    ws_hash: str,
    session_id: str,
    workspace_path: Path,
    lines: list[str],
    sub_executions: dict[str, list[str]] | None = None,
) -> Path:
    sdir = kiro_dir / "sessions" / ws_hash / session_id
    sdir.mkdir(parents=True, exist_ok=True)
    meta = {
        "schemaVersion": "1.0.0",
        "id": session_id,
        "title": f"Session {session_id}",
        "agentMode": "default",
        "modelId": "claude-sonnet-4",
        "workspacePaths": [str(workspace_path)],
        "createdAt": "2026-12-15T10:00:00Z",
        "lastModifiedAt": "2026-12-15T10:05:00Z",
        "status": "idle",
    }
    (sdir / "session.json").write_text(json.dumps(meta), encoding="utf-8")
    (sdir / "messages.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    if sub_executions:
        sub_dir = sdir / "sub-executions"
        sub_dir.mkdir(parents=True, exist_ok=True)
        for sid, slines in sub_executions.items():
            (sub_dir / f"{sid}.jsonl").write_text("\n".join(slines) + "\n", encoding="utf-8")
    return sdir


def _turn_lines(exec_id: str, prompt: str, reply: str, *, complete: bool = True) -> list[str]:
    out = [
        json.dumps({"id": f"{exec_id}-u", "timestamp": "2026-12-15T10:00:01Z", "payload": {"type": "user", "content": prompt}}),
        json.dumps({"id": f"{exec_id}-s", "timestamp": "2026-12-15T10:00:02Z", "payload": {"type": "turn_start", "executionId": exec_id}}),
        json.dumps({"id": f"{exec_id}-a", "timestamp": "2026-12-15T10:00:03Z", "payload": {"type": "assistant", "operationType": "Say", "content": reply, "executionId": exec_id}}),
    ]
    if complete:
        out.append(json.dumps({"id": f"{exec_id}-e", "timestamp": "2026-12-15T10:00:04Z", "payload": {"type": "turn_end", "executionId": exec_id, "stopReason": "end_turn"}}))
    return out


def test_sync_segregates_repos_skips_internal_non_git_and_opt_out(tmp_path: Path):
    kiro_dir = tmp_path / ".kiro"
    state_dir = tmp_path / "state"

    repo_a = _init_git_repo(tmp_path / "repos" / "payments", "git@github.com:acme/payments-api.git")
    repo_b = _init_git_repo(tmp_path / "repos" / "billing", "https://github.com/acme/billing-ui.git")
    repo_off = _init_git_repo(tmp_path / "repos" / "secret-repo", "https://github.com/acme/secret-repo.git")
    (repo_off / ".unpack.yml").write_text("capture: off\n", encoding="utf-8")
    repo_meta = _init_git_repo(tmp_path / "repos" / "meta-only", "https://github.com/acme/meta-only.git")
    (repo_meta / ".unpack.yml").write_text("capture: metadata\n", encoding="utf-8")

    # Add steering + skill + MCP config to repo_a and an .env secret to verify redaction
    (repo_a / ".kiro" / "steering").mkdir(parents=True)
    (repo_a / ".kiro" / "steering" / "retries.md").write_text(
        "---\ninclusion: fileMatch\nfileMatchPattern: src/**\n---\nAlways use retry_http.\n",
        encoding="utf-8",
    )
    (repo_a / ".kiro" / "skills" / "db-migrate").mkdir(parents=True)
    (repo_a / ".kiro" / "skills" / "db-migrate" / "SKILL.md").write_text(
        "---\nname: db-migrate\ndescription: Run alembic check on schema edits\n---\nRun alembic.\n",
        encoding="utf-8",
    )
    (repo_a / ".kiro" / "settings").mkdir(parents=True)
    (repo_a / ".kiro" / "settings" / "mcp.json").write_text(
        json.dumps({"mcpServers": {"jira": {"command": "npx", "env": {"JIRA_TOKEN": "supersecret"}}}}),
        encoding="utf-8",
    )
    (repo_a / ".env").write_text("MY_SECRET_KEY=super_secret_value_12345\n", encoding="utf-8")

    non_git = tmp_path / "scratch"
    non_git.mkdir()
    eval_stage = state_dir / "eval-stage"
    eval_stage.mkdir(parents=True)

    # Also drop one legacy V2 file under sessions/cli/
    legacy_dir = kiro_dir / "sessions" / "cli"
    legacy_dir.mkdir(parents=True)
    (legacy_dir / "old-v2.jsonl").write_text("{}\n", encoding="utf-8")

    _write_kiro_session(kiro_dir, "ws_a", "sess_a", repo_a, _turn_lines("e1", "Use super_secret_value_12345", "Done"))
    _write_kiro_session(kiro_dir, "ws_b", "sess_b", repo_b, _turn_lines("e1", "Fix button", "Fixed"))
    _write_kiro_session(kiro_dir, "ws_off", "sess_off", repo_off, _turn_lines("e1", "Private", "Ok"))
    _write_kiro_session(kiro_dir, "ws_meta", "sess_meta", repo_meta, _turn_lines("e1", "Sensitive prompt", "Sensitive reply"))
    _write_kiro_session(kiro_dir, "ws_ng", "sess_ng", non_git, _turn_lines("e1", "Notes", "Ok"))
    _write_kiro_session(kiro_dir, "ws_ev", "sess_eval", eval_stage, _turn_lines("e1", "Analyze", "{}"))

    received: list[dict] = []
    cfg = KiroWatcherConfig(server_url="http://127.0.0.1:8000", kiro_dir=kiro_dir, state_dir=state_dir)
    rep = sync_once(cfg, sender=lambda p: (received.append(p), {"ok": True})[1])

    assert rep.sessions_scanned == 6
    assert rep.sessions_skipped_internal == 1
    assert rep.sessions_skipped_non_git == 1
    assert rep.sessions_skipped_opt_out == 1
    assert rep.legacy_v2_count == 1
    assert rep.turns_sent == 3

    by_repo = {f"{p['repo']['owner']}/{p['repo']['name']}": p for p in received}
    assert set(by_repo.keys()) == {"acme/payments-api", "acme/billing-ui", "acme/meta-only"}

    # Secret value from .env was redacted locally before upload
    pay_payload = by_repo["acme/payments-api"]
    assert "super_secret_value_12345" not in json.dumps(pay_payload)
    assert pay_payload["redactions"]
    # Workspace snapshot captured steering, skill, and MCP server metadata WITHOUT env values
    snap = pay_payload["workspace_snapshot"]
    assert snap is not None
    assert snap["steering"][0]["inclusion"] == "fileMatch"
    assert snap["skills"][0]["name"] == "db-migrate"
    assert snap["mcp_servers"][0]["name"] == "jira"
    assert "supersecret" not in json.dumps(snap)

    # Metadata-only repo stripped text locally
    meta_payload = by_repo["acme/meta-only"]
    assert meta_payload["capture_mode"] == "metadata"
    assert "Sensitive prompt" not in json.dumps(meta_payload)
    assert "[METADATA_ONLY]" in json.dumps(meta_payload)
    assert meta_payload["workspace_snapshot"] is None


def test_incremental_cursor_waits_for_turn_end_and_sends_snapshot_once(tmp_path: Path):
    kiro_dir = tmp_path / ".kiro"
    state_dir = tmp_path / "state"
    repo = _init_git_repo(tmp_path / "repo", "https://github.com/acme/app.git")

    # Turn 1 complete, Turn 2 in progress (no turn_end yet)
    initial_lines = _turn_lines("e1", "First prompt", "First reply", complete=True) + _turn_lines(
        "e2", "Second prompt", "Thinking...", complete=False
    )
    sdir = _write_kiro_session(kiro_dir, "ws_1", "sess_inc", repo, initial_lines)

    sent: list[dict] = []
    cfg = KiroWatcherConfig(server_url="http://127.0.0.1:8000", kiro_dir=kiro_dir, state_dir=state_dir)

    rep1 = sync_once(cfg, sender=lambda p: (sent.append(p), {"ok": True})[1])
    assert rep1.turns_sent == 1
    assert sent[0]["turn_index"] == 1
    assert sent[0]["workspace_snapshot"] is not None

    # Second tick before Turn 2 ends sends nothing
    rep2 = sync_once(cfg, sender=lambda p: (sent.append(p), {"ok": True})[1])
    assert rep2.turns_sent == 0

    # Now Turn 2 finishes -> only Turn 2 is sent, without resending Turn 1 or workspace snapshot
    with (sdir / "messages.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(
            json.dumps({"id": "e2-e", "timestamp": "2026-12-15T10:01:00Z", "payload": {"type": "turn_end", "executionId": "e2", "stopReason": "end_turn"}})
            + "\n"
        )

    rep3 = sync_once(cfg, sender=lambda p: (sent.append(p), {"ok": True})[1])
    assert rep3.turns_sent == 1
    assert len(sent) == 2
    assert sent[1]["turn_index"] == 2
    assert "Second prompt" in json.dumps(sent[1]["lines"])
    assert sent[1]["workspace_snapshot"] is None


def test_offline_spool_retries_and_drains_on_recovery(tmp_path: Path):
    kiro_dir = tmp_path / ".kiro"
    state_dir = tmp_path / "state"
    repo = _init_git_repo(tmp_path / "repo", "https://github.com/acme/offline-test.git")
    _write_kiro_session(kiro_dir, "ws_1", "sess_off_spool", repo, _turn_lines("e1", "Hi", "Hello"))

    cfg = KiroWatcherConfig(server_url="http://127.0.0.1:8000", kiro_dir=kiro_dir, state_dir=state_dir)

    def _failing_sender(_payload: dict) -> dict:
        raise IngestError("server down")

    rep_down = sync_once(cfg, sender=_failing_sender)
    assert rep_down.turns_sent == 0
    assert rep_down.turns_spooled == 1
    assert rep_down.spool_remaining == 1

    # Server comes back up -> spool drains without re-reading messages.jsonl
    delivered: list[dict] = []
    rep_up = sync_once(cfg, sender=lambda p: (delivered.append(p), {"ok": True})[1])
    assert rep_up.spool_drained == 1
    assert rep_up.spool_remaining == 0
    assert rep_up.turns_sent == 0
    assert len(delivered) == 1
    assert delivered[0]["session"]["session_id"] == "sess_off_spool"


def test_process_lock_prevents_concurrent_watchers(tmp_path: Path):
    lock1 = ProcessLock(tmp_path)
    lock2 = ProcessLock(tmp_path)
    assert lock1.acquire() is True
    assert lock2.acquire() is False
    lock1.release()
    assert lock2.acquire() is True
    lock2.release()


def test_install_and_uninstall_services_macos_and_linux(tmp_path: Path):
    # macOS launchd plist
    mac = install_watcher_service(
        server_url="http://127.0.0.1:8000",
        token="tok_local",
        system_override="Darwin",
        home_override=tmp_path / "mac_home",
        config_path=tmp_path / "mac_cfg.json",
        state_dir=tmp_path / "mac_state",
        start_service=False,
    )
    assert mac["service_path"].is_file()
    plist = mac["service_path"].read_text(encoding="utf-8")
    assert "<key>RunAtLoad</key>" in plist
    assert "<key>KeepAlive</key>" in plist

    un_mac = uninstall_watcher_service(
        remove_config=True,
        system_override="Darwin",
        home_override=tmp_path / "mac_home",
        config_path=tmp_path / "mac_cfg.json",
        stop_service=False,
    )
    assert un_mac == {"removed_service": True, "removed_config": True}

    # Linux systemd user unit
    lin = install_watcher_service(
        server_url="http://127.0.0.1:8000",
        system_override="Linux",
        home_override=tmp_path / "lin_home",
        config_path=tmp_path / "lin_cfg.json",
        state_dir=tmp_path / "lin_state",
        start_service=False,
    )
    assert lin["service_path"].is_file()
    unit = lin["service_path"].read_text(encoding="utf-8")
    assert "ExecStart=" in unit
    assert "Restart=on-failure" in unit


def test_inspect_golden_fixture_and_cli_parser():
    data = inspect_session_dir(FIXTURE_DIR)
    assert data["meta"]["session_id"] == "sess_demo_001"
    assert len(data["turns"]) == 3
    assert data["turns"][0]["tier0"]["should_run_llm"] is True
    assert data["turns"][2]["tier0"]["should_run_llm"] is False

    parser = build_parser()
    args = parser.parse_args(["kiro", "inspect", "--session", str(FIXTURE_DIR), "--json"])
    assert args.command == "kiro"
    assert args.kiro_command == "inspect"
    assert args.json is True


def test_workspace_snapshot_handles_missing_kiro_folders(tmp_path: Path):
    snap = capture_workspace_snapshot(tmp_path, kiro_dir=tmp_path / "empty_kiro")
    assert snap == {"steering": [], "skills": [], "repo_docs": [], "mcp_servers": [], "specs": []}

    (tmp_path / "CLAUDE.md").write_text("# Rules\nUse pytest.\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    snap2 = capture_workspace_snapshot(tmp_path, kiro_dir=tmp_path / "empty_kiro")
    assert [d["path"] for d in snap2["repo_docs"]] == ["CLAUDE.md", "README.md"]
