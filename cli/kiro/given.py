"""Puts together what the agent of a session was given, when more than one repository had a part in it."""

from __future__ import annotations

import io
import os
import subprocess
import tarfile
import tempfile
from pathlib import Path
from typing import Any

from cli.adapter import KINDS
from cli.where import Where
from unpack_core.guidance import Agents, covers, for_agents
from unpack_core.shell import with_home
from unpack_core.snapshot import capture_workspace_snapshot
from unpack_core.timeline import name_path


def snapshot_at(root: Path, when: float, listed: Agents | None = None) -> dict[str, Any] | None:
    """Guidance as it was committed at a past time. None when git can't tell."""
    def _git(*args: str) -> bytes | None:
        res = subprocess.run(["git", *args], cwd=root, capture_output=True, timeout=20, check=False)
        return res.stdout if res.returncode == 0 else None

    rev = (_git("rev-list", "-1", f"--before={int(when)}", "HEAD") or b"").decode().strip()
    if not rev:
        return None
    names = (_git("ls-tree", "-r", "--name-only", "-z", rev) or b"").decode(errors="replace").split("\0")
    wanted = [n for n in names if n.startswith((".kiro/agents/", ".kiro/steering/", ".kiro/skills/", ".agents/skills/")) or n in ("AGENTS.md", "CLAUDE.md", "README.md")
              or any(covers(patterns, n) for agent in (listed or {}).values() for patterns in agent.values())]
    with tempfile.TemporaryDirectory() as tmp:
        if wanted:
            data = _git("archive", "--format=tar", rev, "--", *wanted[:300])
            if data is None:
                return None
            with tarfile.open(fileobj=io.BytesIO(data)) as tar:
                tar.extractall(tmp, filter="data")
        # Personal guidance files have no history, so they are left out rather than guessed. Personal agents may list a skill of the repository.
        return capture_workspace_snapshot(Path(tmp), kiro_dir=Path(tmp) / "none/.kiro", agents_dir=Path.home() / ".kiro", listed=listed)


def combine(where: Where, parts: dict[str, dict[str, Any]], names: list[str], cwd: str) -> dict[str, Any] | None:
    """One snapshot from those of each repository (`parts`, by name). Each item says which repository it is from (`repo`, none for the one
    where the work happened) and its path begins with that name, so that two files called `.kiro/steering/rules.md` stay apart."""
    if not parts:
        return None
    opened_first = sorted(parts, key=lambda n: not _is_open(where, n))
    first = parts[opened_first[0]]
    places = where.places() or {}
    repos = [*places.get("repos", []), *([{"root": places["root"], "name": ""}] if places.get("root") else [])]
    out: dict[str, Any] = {**first, "agents": {}, "git": parts.get(where.name, {}).get("git") or {}, **{k: [] for k in KINDS}}
    out["mcp_servers"] = [m for n in opened_first for m in parts[n].get("mcp_servers", [])
                          if (m.get("scope") == "global" and n == opened_first[0]) or (m.get("scope") != "global" and _is_open(where, n))]
    listed_only = set()
    for n in opened_first:
        snap, prefix = parts[n], "" if n == where.name else f"{n}:"
        other = next((o for o in where.others if o.name == n), None)
        is_open, home = _is_open(where, n), bool(names) and n == where.agent_repo
        if other and not other.opened and not other.changed:
            listed_only.add(n)
        extra = {k: v for k, v in (("repo", n if prefix else ""), ("not_opened", not is_open), ("everywhere", home and bool(prefix))) if v}
        for kind in KINDS:
            for i in snap.get(kind, []):
                if i.get("scope") == "global":
                    out[kind] += [i] if n == opened_first[0] else []
                else:
                    out[kind].append(i | extra | {"path": prefix + i["path"]})
        own = set(snap.get("own_agents", snap.get("agents", {})))
        for name, files in snap.get("agents", {}).items():
            if name in out["agents"] and name not in own:
                continue
            if is_open and (n == opened_first[0] or name in own):
                base = prefix
            elif n == opened_first[0] and name not in own:
                base = cwd + "/"  # a personal agent's paths start from the folder that was opened
            elif listed_only:
                base = prefix
            else:
                continue
            patterns = {k: [_pattern(p, base, cwd, repos) for p in v] for k, v in files.items()}
            before = out["agents"].get(name) if n in listed_only else None
            out["agents"][name] = {k: [*(before or {}).get(k, []), *(p for p in v if p not in (before or {}).get(k, []))] for k, v in patterns.items()}
    out = for_agents(out, names)
    for kind in ("steering", "skills", "repo_docs"):
        kept = [i for i in out[kind] if i.get("repo") not in listed_only or not i.get("not_opened")]
        out[kind] = [_from_afar(i, where) if i.get("repo") else i for i in kept]
    return out | {"agents_unsure": where.agent_unsure} if where.agent_unsure else out


def _is_open(where: Where, name: str) -> bool:
    return where.opened if name == where.name else any(o.opened for o in where.others if o.name == name)


def _pattern(p: str, base: str, cwd: str, repos: list[dict[str, Any]]) -> str:
    if p.startswith("!"):
        return p
    if ".." in p.split("/") and not p.startswith(("/", "~")):
        p = os.path.normpath(os.path.join(cwd, p))
    full = with_home(p, str(Path.home()))
    if not full.startswith("/"):
        return base + p
    named = name_path(full, repos)
    return named if named != full else p


def _from_afar(item: dict[str, Any], where: Where) -> dict[str, Any]:
    """What a custom agent's file lists goes with it. Through the session that started this one, nobody knows whether it arrived."""
    if item.get("given_by") or item["kind"] == "skill" and item["repo"] == where.agent_repo:
        item = item | {"everywhere": True}
    if where.agent_unsure and item["repo"] == where.agent_repo:
        item = {k: v for k, v in item.items() if k != "given_by"} | ({"loads": "on_request", "problem": "", "problem_detail": ""} if item["kind"] == "skill" else {})
    return item
