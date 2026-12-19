"""Generic harness-agnostic AnalyzerAgentSpec and native agent.json generators.

Any CLI harness (Kiro CLI today; Claude Code / Gemini CLI in the future) can load a read-only
`unpack_db` MCP server without granting shell or filesystem tools, and without loading the user's
personal MCP servers.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..config import settings

MCP_SERVER_NAME = "unpack_db"
KIRO_ANALYZER_AGENT_NAME = "unpack-analyzer"


@dataclass(frozen=True)
class MCPScope:
    """Read-only scope passed into Tier 2 (session collation) and Tier 3 (repo synthesis) runs."""

    repo_id: int
    session_id: int | None = None
    max_calls: int = 6
    database_url: str | None = None


@dataclass(frozen=True)
class AnalyzerAgentSpec:
    """Harness-neutral specification for an Unpack analyzer agent with read-only Postgres MCP."""

    name: str
    description: str
    mcp_server_name: str
    mcp_command: str
    mcp_args: list[str]
    mcp_env: dict[str, str]
    max_calls: int

    def to_kiro_agent_json(self) -> dict[str, Any]:
        """Render a Kiro V3 `.kiro/agents/<name>.json` config locked strictly to `@unpack_db`."""
        return {
            "name": self.name,
            "description": self.description,
            "prompt": None,
            "mcpServers": {
                self.mcp_server_name: {
                    "command": self.mcp_command,
                    "args": list(self.mcp_args),
                    "env": dict(self.mcp_env),
                }
            },
            "tools": [f"@{self.mcp_server_name}"],
            "toolAliases": {},
            "allowedTools": [f"@{self.mcp_server_name}"],
            "resources": [],
            "toolsSettings": {},
            "includeMcpJson": False,
            "model": None,
        }

    def to_claude_mcp_json(self) -> dict[str, Any]:
        """Render a Claude Code `--mcp-config` JSON payload for future harness reuse."""
        return {
            "mcpServers": {
                self.mcp_server_name: {
                    "command": self.mcp_command,
                    "args": list(self.mcp_args),
                    "env": dict(self.mcp_env),
                }
            }
        }


def build_analyzer_agent_spec(scope: MCPScope, *, python_bin: str | None = None) -> AnalyzerAgentSpec:
    """Build a harness-neutral read-only analyzer agent spec scoped to `scope`."""
    py = python_bin or sys.executable
    db_url = scope.database_url or settings.DATABASE_URL
    repo_root = str(Path(__file__).resolve().parents[3])
    env: dict[str, str] = {
        "DATABASE_URL": db_url,
        "PYTHONPATH": repo_root,
        "UNPACK_MCP_REPO_ID": str(scope.repo_id),
        "UNPACK_MCP_MAX_CALLS": str(max(1, int(scope.max_calls))),
    }
    if scope.session_id is not None:
        env["UNPACK_MCP_SESSION_ID"] = str(scope.session_id)

    return AnalyzerAgentSpec(
        name=KIRO_ANALYZER_AGENT_NAME,
        description="Read-only Unpack analyzer with bounded Postgres MCP queries (zero shell/file tools).",
        mcp_server_name=MCP_SERVER_NAME,
        mcp_command=py,
        mcp_args=["-m", "server.app.mcp_server", "--readonly"],
        mcp_env=env,
        max_calls=max(1, int(scope.max_calls)),
    )


def write_kiro_agent_config(stage_dir: Path, scope: MCPScope, *, python_bin: str | None = None) -> Path:
    """Write `<stage_dir>/.kiro/agents/unpack-analyzer.json` and return its path."""
    spec = build_analyzer_agent_spec(scope, python_bin=python_bin)
    agent_dir = stage_dir / ".kiro" / "agents"
    agent_dir.mkdir(parents=True, exist_ok=True)
    path = agent_dir / f"{spec.name}.json"
    path.write_text(json.dumps(spec.to_kiro_agent_json(), indent=2) + "\n", encoding="utf-8")
    return path
