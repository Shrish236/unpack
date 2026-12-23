"""Workspace Kiro configuration snapshotter (steering, skills, MCP servers, AGENTS.md).

Captured once per session (scrubbed locally before upload) so Unpack knows which steering rules
and skills were *available* in the workspace, not only those that loaded in `messages.jsonl`.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import re
from pathlib import Path
from typing import Any

MAX_FILE_BYTES = 32_000
MAX_FILES_PER_KIND = 40

_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.DOTALL)
_BLOCK_RE = re.compile(r"^([A-Za-z0-9_-]+)\s*:\s*(?:[>|][+-]?)?\s*$")
_KV_RE = re.compile(r"^\s*([A-Za-z0-9_-]+)\s*:\s*(.+?)\s*$")


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Parse simple YAML-style `key: value` frontmatter from a Markdown steering/skill file."""
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}, text
    meta: dict[str, str] = {}
    lines = match.group(1).splitlines()
    for n, line in enumerate(lines):
        if (block := _BLOCK_RE.match(line)) and block.group(1) not in meta:  # the value is on the indented lines below
            below = itertools.takewhile(lambda x: not x.strip() or x[0] in " \t", lines[n + 1 :])
            if text_below := " ".join(x.strip() for x in below if x.strip()):
                meta[block.group(1)] = text_below
            continue
        kv = _KV_RE.match(line)
        if kv and not (line[0] in " \t" and kv.group(1) in meta):
            val = kv.group(2).strip().strip("'\"")
            meta[kv.group(1).strip()] = val
    return meta, text[match.end() :]


def _read_markdown_item(path: Path, rel_path: str, scope: str, *, kind: str = "steering") -> dict[str, Any] | None:
    try:
        raw = path.read_bytes()[:MAX_FILE_BYTES].decode("utf-8", errors="replace")
    except OSError:
        return None
    meta, body = parse_frontmatter(raw)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return {
        "path": rel_path,
        "kind": kind,
        "scope": scope,
        "content_hash": digest,
        "frontmatter": meta,
        "inclusion": meta.get("inclusion", "always" if kind == "steering" else "manual"),
        "file_match_pattern": meta.get("fileMatchPattern") or meta.get("file_match_pattern") or "",
        "description": meta.get("description", ""),
        "name": meta.get("name") or path.parent.name if path.name.upper() == "SKILL.MD" else path.stem,
        "text": body[:MAX_FILE_BYTES],
        "first_line": raw[: len(raw) - len(body)].count("\n") + 1,  # where `text` starts in the file
    }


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
    ):
        if not base_dir.is_dir():
            continue
        for skill_md in sorted(base_dir.rglob("SKILL.md"))[:MAX_FILES_PER_KIND]:
            if skill_md.is_file():
                rel = f"{prefix}/{skill_md.relative_to(base_dir).as_posix()}"
                item = _read_markdown_item(skill_md, rel, scope, kind="skill")
                if item:
                    skills.append(item)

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
