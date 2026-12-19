"""Integration tests for the read-only Unpack MCP server, generic agent.json renderer, and KiroCLIClient MCP wiring."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys

import pytest
from pydantic import BaseModel

from server.app.config import settings
from server.app.db import session_scope
from server.app.llm.agent_config import (
    KIRO_ANALYZER_AGENT_NAME,
    MCP_SERVER_NAME,
    MCPScope,
    build_analyzer_agent_spec,
    write_kiro_agent_config,
)
from server.app.llm.kiro_cli import KiroCLIClient, resolve_kiro_binary
from server.app.models import AgentSession, Repo, RepoSuggestion, Turn, TurnFinding


class _SimpleOut(BaseModel):
    ok: bool


def test_agent_config_renders_valid_kiro_and_claude_json(tmp_path):
    scope = MCPScope(repo_id=7, session_id=42, max_calls=4, database_url="postgresql://unpack:unpackpass@localhost:5432/unpack")
    spec = build_analyzer_agent_spec(scope)
    kiro_cfg = spec.to_kiro_agent_json()
    assert kiro_cfg["name"] == KIRO_ANALYZER_AGENT_NAME
    assert kiro_cfg["includeMcpJson"] is False
    assert kiro_cfg["tools"] == [f"@{MCP_SERVER_NAME}"]
    assert kiro_cfg["allowedTools"] == [f"@{MCP_SERVER_NAME}"]
    assert kiro_cfg["mcpServers"][MCP_SERVER_NAME]["env"]["UNPACK_MCP_REPO_ID"] == "7"
    assert kiro_cfg["mcpServers"][MCP_SERVER_NAME]["env"]["UNPACK_MCP_SESSION_ID"] == "42"
    assert kiro_cfg["mcpServers"][MCP_SERVER_NAME]["env"]["UNPACK_MCP_MAX_CALLS"] == "4"

    claude_cfg = spec.to_claude_mcp_json()
    assert MCP_SERVER_NAME in claude_cfg["mcpServers"]

    # Validate generated Kiro agent.json with real `kiro-cli agent validate` when installed!
    path = write_kiro_agent_config(tmp_path, scope)
    kiro_bin = resolve_kiro_binary()
    if kiro_bin:
        res = subprocess.run([kiro_bin, "agent", "validate", "--path", str(path)], capture_output=True, text=True, check=False)
        assert res.returncode == 0, f"kiro-cli agent validate failed: {res.stdout} {res.stderr}"


@pytest.mark.asyncio
async def test_readonly_mcp_server_stdio_tools_scoping_and_call_budget(client):
    async with session_scope() as db:
        repo_a = Repo(owner="acme", name="repo-a", remote_url="https://github.com/acme/repo-a.git")
        repo_b = Repo(owner="acme", name="repo-b", remote_url="https://github.com/acme/repo-b.git")
        db.add_all([repo_a, repo_b])
        await db.flush()

        sess_a = AgentSession(
            repo_id=repo_a.id,
            external_session_id="sess_a_1",
            title="Fix retry loop",
            model_id="claude-sonnet-4",
            workspace_snapshot={
                "steering": [{"path": ".kiro/steering/testing.md", "inclusion": "always", "text": "Use pytest -q."}],
                "skills": [{"name": "db-migrate", "path": ".kiro/skills/db-migrate/SKILL.md", "description": "Run alembic"}],
                "mcp_servers": [{"name": "jira", "transport": "stdio"}],
            },
            running_state={"goal": "Fix retry loop"},
        )
        sess_b = AgentSession(repo_id=repo_b.id, external_session_id="sess_b_1", title="Secret repo B")
        db.add_all([sess_a, sess_b])
        await db.flush()

        turn_a = Turn(
            session_id=sess_a.id,
            repo_id=repo_a.id,
            turn_index=1,
            prompt="Run pytest and fix timeout",
            stop_reason="end_turn",
            credits=0.45,
            tool_calls_count=2,
            failed_tool_calls=1,
            steering_loaded=[".kiro/steering/testing.md"],
            parsed={
                "tool_calls": [
                    {"tool_name": "execute_bash", "status": "error", "is_error": True, "command": "pytest", "output_preview": "AssertionError"}
                ],
                "assistant_messages": ["Fixed the retry timeout."],
            },
            tier0_signals={"context_usage_pct": 42.5, "flags": [{"flag": "tool_error", "detail": "pytest failed"}]},
            status="done",
        )
        turn_b = Turn(session_id=sess_b.id, repo_id=repo_b.id, turn_index=1, prompt="Secret B turn", status="done")
        db.add_all([turn_a, turn_b])
        await db.flush()

        finding_a = TurnFinding(
            repo_id=repo_a.id,
            session_id=sess_a.id,
            turn_id=turn_a.id,
            kind="tool",
            type="command_failure",
            statement="Always run pytest via .venv/bin/pytest",
            entity_key="cmd:pytest",
            quote="Run pytest and fix timeout",
            source="llm",
        )
        db.add(finding_a)
        db.add(
            RepoSuggestion(
                repo_id=repo_a.id,
                fingerprint="fp:s1",
                kind="steering",
                title="Use .venv/bin/pytest",
                statement="Run tests using .venv/bin/pytest",
                status="dismissed",
            )
        )
        await db.flush()
        repo_a_id = int(repo_a.id)
        sess_a_id = int(sess_a.id)
        turn_a_id = int(turn_a.id)
        turn_b_id = int(turn_b.id)

    # Spawn real MCP server over stdio with max_calls=7
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_repo_sessions", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "get_session_overview", "arguments": {"session_id": str(sess_a_id)}}},
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "get_turn_detail", "arguments": {"session_id": str(sess_a_id), "turn_index": 1, "include_tool_outputs": True}}},
        # Cross-repo access MUST be rejected!
        {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "get_turn_detail", "arguments": {"turn_id": turn_b_id}}},
        {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "get_workspace_config", "arguments": {"path": "testing.md"}}},
        {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "get_existing_suggestions", "arguments": {}}},
        # 7th tool call MUST hit max_calls=6 budget cap!
        {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "search_repo_findings", "arguments": {"entity_key": "cmd:pytest"}}},
    ]
    stdin_payload = "\n".join(json.dumps(r) for r in requests) + "\n"
    env = os.environ.copy()
    env["DATABASE_URL"] = settings.DATABASE_URL
    env["UNPACK_MCP_REPO_ID"] = str(repo_a_id)
    env["UNPACK_MCP_SESSION_ID"] = str(sess_a_id)
    env["UNPACK_MCP_MAX_CALLS"] = "6"

    import asyncio

    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "server.app.mcp_server",
        "--readonly",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(stdin_payload.encode("utf-8")), timeout=15)
    assert proc.returncode == 0, stderr_b.decode("utf-8", errors="replace")
    stdout = stdout_b.decode("utf-8")
    responses = {r["id"]: r["result"] for r in (json.loads(ln) for ln in stdout.splitlines() if ln.strip())}

    assert responses[1]["serverInfo"]["name"] == "unpack_db"
    assert f"session_id={sess_a_id}" in responses[1]["instructions"]
    assert len(responses[2]["tools"]) == 6

    list_res = json.loads(responses[3]["content"][0]["text"])
    assert [s["external_session_id"] for s in list_res["sessions"]] == ["sess_a_1"]
    assert list_res["sessions"][0]["session_id"] == sess_a_id

    ov_res = json.loads(responses[4]["content"][0]["text"])
    assert ov_res["session_id"] == sess_a_id
    assert ov_res["turns"][0]["turn_id"] == turn_a_id

    td_res = json.loads(responses[5]["content"][0]["text"])
    assert td_res["turn_id"] == turn_a_id
    assert td_res["tool_calls"][0]["output_preview"] == "AssertionError"

    # Cross-repo turn blocked
    assert responses[6]["isError"] is True

    ws_res = json.loads(responses[7]["content"][0]["text"])
    assert "Use pytest -q." in ws_res["text"]

    sug_res = json.loads(responses[8]["content"][0]["text"])
    assert sug_res["suggestions"][0]["status"] == "dismissed"

    # 7th call rejected by hard max_calls cap
    assert responses[9]["isError"] is True
    assert "mcp_call_budget_exhausted" in responses[9]["content"][0]["text"]


@pytest.mark.asyncio
async def test_kiro_cli_client_attaches_agent_json_for_mcp_scope_and_cleans_up(tmp_path):
    log_file = tmp_path / "kiro_mcp_invocations.jsonl"
    fake_bin = tmp_path / "kiro-cli"
    fake_bin.write_text(
        f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
argv = sys.argv[1:]
agent_file = Path(os.getcwd()) / ".kiro" / "agents" / "unpack-analyzer.json"
entry = {{
    "argv": argv,
    "cwd": os.getcwd(),
    "agent_exists": agent_file.is_file(),
    "agent_json": json.loads(agent_file.read_text()) if agent_file.is_file() else None,
}}
with open({str(log_file)!r}, "a") as fh:
    fh.write(json.dumps(entry) + "\\n")
if "--delete-session" in argv:
    sys.exit(0)
_ = sys.stdin.read()
print(json.dumps({{"type": "metadata", "data": {{"sessionId": "sess_mcp_01", "meteringUsage": [{{"value": 0.08, "unit": "credit"}}]}}}}))
print(json.dumps({{"type": "sessionUpdate", "data": {{"sessionId": "sess_mcp_01", "update": {{"sessionUpdate": "tool_call", "toolCallId": "t1"}}}}}}))
print(json.dumps({{"type": "runFinished", "data": {{"sessionId": "sess_mcp_01", "finalText": '{{"ok": true}}', "finalTextTruncated": False}}}}))
""",
        encoding="utf-8",
    )
    fake_bin.chmod(fake_bin.stat().st_mode | stat.S_IEXEC)

    stage = tmp_path / "eval-stage"
    llm = KiroCLIClient(binary=str(fake_bin), stage_dir=stage, model="claude-haiku-5.5")
    raw = await llm.generate_json(
        model="claude-haiku-5.5",
        system_prompt="Analyze session",
        user_prompt="Digest",
        response_schema=_SimpleOut,
        temperature=None,
        max_output_tokens=1000,
        timeout_s=15,
        mcp_scope=MCPScope(repo_id=3, session_id=12, max_calls=4, database_url="postgresql://x"),
    )
    assert raw.credits_used == pytest.approx(0.08)
    assert raw.mcp_tool_calls == 1
    assert raw.backend == "kiro"
    assert raw.execution_mode == "harness_cli"

    entries = [json.loads(ln) for ln in log_file.read_text().splitlines()]
    chat_entry = entries[0]
    assert "--agent" in chat_entry["argv"]
    assert "unpack-analyzer" in chat_entry["argv"]
    assert "--trust-tools=@unpack_db" in chat_entry["argv"]
    assert chat_entry["agent_exists"] is True
    assert chat_entry["agent_json"]["includeMcpJson"] is False
    # Ephemeral run stage dir cleaned up afterwards
    assert not list(stage.glob("run-*"))
