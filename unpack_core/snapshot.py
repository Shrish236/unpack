"""Workspace Kiro configuration snapshotter (steering, skills, MCP servers, AGENTS.md).

Captured once per session (scrubbed locally before upload) so Unpack knows which steering rules
and skills were *available* in the workspace, not only those that loaded in `messages.jsonl`.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .guidance import mark_same_names, read_file

MAX_FILE_BYTES = 32_000
MAX_FILES_PER_KIND = 40

def _read_markdown_item(path: Path, rel_path: str, scope: str, *, kind: str = "steering") -> dict[str, Any] | None:
    try:
        raw = path.read_bytes()[:MAX_FILE_BYTES].decode("utf-8", errors="replace")
    except OSError:
        return None
    facts = read_file(raw, kind=kind, path=rel_path)
    return {
        "path": rel_path, "kind": kind, "scope": scope, "content_hash": hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16], **facts,
        "inclusion": facts["inclusion"] or ("always" if kind == "steering" else "manual"),
        "file_match_pattern": ", ".join(facts["patterns"]),
    }


def _skill_files(base: Path) -> list[Path]:
    """Also those the agent will not find, so that they can be reported. A Mac finds `skill.md` as `SKILL.md`."""
    found = [p for p in base.rglob("*") if p.name.lower() == "skill.md" and p.is_file()]
    return sorted((p.with_name("SKILL.md") if p.with_name("SKILL.md").is_file() else p for p in found), key=str)[:MAX_FILES_PER_KIND]


def _read_mcp_servers(path: Path, scope: str) -> list[dict[str, Any]]:
    """Read MCP server names/transport metadata without leaking env secret values."""
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return []
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        return []
    out: list[dict[str, Any]] = []
    for name, cfg in sorted(servers.items()):
        if not isinstance(cfg, dict):
            continue
        out.append({
            "name": str(name),
            "scope": scope,
            "disabled": bool(cfg.get("disabled", False)),
            "command": str(cfg.get("command") or ""),
            "url": str(cfg.get("url") or ""),
            "env_keys": sorted(str(k) for k in (cfg.get("env") or {}))
            if isinstance(cfg.get("env"), dict)
            else [],
        })
    return out


def capture_workspace_snapshot(
    repo_root: Path,
    *,
    kiro_dir: Path | None = None,
) -> dict[str, Any]:
    """Read Kiro steering docs, skills, MCP server metadata, specs, and repo guidance Markdown files."""
    user_kiro = kiro_dir or (Path.home() / ".kiro")
    steering: list[dict[str, Any]] = []
    skills: list[dict[str, Any]] = []
    repo_docs: list[dict[str, Any]] = []
    mcp_servers: list[dict[str, Any]] = []
    specs: list[str] = []

    # Workspace steering (.kiro/steering/*.md and AGENTS.md)
    ws_steering = repo_root / ".kiro" / "steering"
    if ws_steering.is_dir():
        for md in sorted(ws_steering.rglob("*.md"))[:MAX_FILES_PER_KIND]:
            if md.is_file():
                rel = md.relative_to(repo_root).as_posix()
                item = _read_markdown_item(md, rel, "workspace", kind="steering")
                if item:
                    steering.append(item)

    agents_md = repo_root / "AGENTS.md"
    if agents_md.is_file():
        item = _read_markdown_item(agents_md, "AGENTS.md", "workspace", kind="steering")
        if item:
            steering.append(item)

    # Repo guidance docs (CLAUDE.md, README.md) so analyzers can propose edits to existing docs
    for doc_name in ("CLAUDE.md", "README.md"):
        doc_path = repo_root / doc_name
        if doc_path.is_file():
            item = _read_markdown_item(doc_path, doc_name, "workspace", kind="repo_doc")
            if item:
                repo_docs.append(item)

    # Global steering (~/.kiro/steering/*.md)
    global_steering = user_kiro / "steering"
    if global_steering.is_dir():
        for md in sorted(global_steering.rglob("*.md"))[:MAX_FILES_PER_KIND]:
            if md.is_file():
                rel = f"~/.kiro/steering/{md.relative_to(global_steering).as_posix()}"
                item = _read_markdown_item(md, rel, "global", kind="steering")
                if item:
                    steering.append(item)

    # Workspace & global skills (.kiro/skills/*/SKILL.md)
    for base_dir, scope, prefix in (
        (repo_root / ".kiro" / "skills", "workspace", ".kiro/skills"),
        (user_kiro / "skills", "global", "~/.kiro/skills"),
        (repo_root / ".agents" / "skills", "workspace", ".agents/skills"),
        (user_kiro.parent / ".agents" / "skills", "global", "~/.agents/skills"),
    ):
        if not base_dir.is_dir():
            continue
        for skill_md in _skill_files(base_dir):
            rel = f"{prefix}/{skill_md.relative_to(base_dir).as_posix()}"
            item = _read_markdown_item(skill_md, rel, scope, kind="skill")
            if item:
                skills.append(item)
    mark_same_names(steering, skills)

    # MCP server definitions (metadata only, no env values)
    mcp_servers.extend(_read_mcp_servers(repo_root / ".kiro" / "settings" / "mcp.json", "workspace"))
    mcp_servers.extend(_read_mcp_servers(user_kiro / "settings" / "mcp.json", "global"))

    # Spec folder names (.kiro/specs/<spec-name>/)
    specs_dir = repo_root / ".kiro" / "specs"
    if specs_dir.is_dir():
        specs = sorted(p.name for p in specs_dir.iterdir() if p.is_dir())[:MAX_FILES_PER_KIND]

    return {
        "steering": steering,
        "skills": skills,
        "repo_docs": repo_docs,
        "mcp_servers": mcp_servers,
        "specs": specs,
    }
