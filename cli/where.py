"""What every harness says about where a session worked, and what a repository allows to be read of it."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from unpack_core.guidance import Agents

_UNPACK_YML_CAPTURE_RE = re.compile(r"^\s*[\"']?capture[\"']?\s*:\s*(.*?)\s*(?:\s#.*)?$", re.IGNORECASE)


def read_unpack_yml_mode(repo_root: Path) -> str | None:
    """Read optional `.unpack.yml` capture mode (`off` | `metadata` | `full`). Any other word counts as `off`: whoever wrote it wanted a limit."""
    cfg = repo_root / ".unpack.yml"
    if not cfg.is_file():
        return None
    try:
        for line in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
            m = _UNPACK_YML_CAPTURE_RE.match(line)
            if m:
                mode = m.group(1).strip("\"' ").lower()
                return mode if mode in ("metadata", "full") else "off"
    except OSError:
        return "off"
    return None


@dataclass(frozen=True)
class Project:
    """What a session belongs to."""

    ref: dict[str, Any]  # owner, name, default_branch, remote_url; the owner is "local" without a known remote
    root: Path | None  # none when the folder is gone, or is no project folder at all
    kind: str  # "repo": opened in it. "inside": a repository below the folder that was opened. "folder": no git here. "gone". "none".
    # "worktree": the repository of a worktree that was deleted, so what the agent had there is not known.
    worktree: str = ""  # the name of the worktree the session was opened in


@dataclass(frozen=True)
class Other:
    """A repository beside the one where the work happened."""

    ref: dict[str, Any]
    root: Path
    roots: tuple[str, ...] = ()  # all the folders it was seen in
    opened: bool = False  # so its steering and skills load
    changed: int = 0  # files
    agent: bool = False  # the custom agent comes from here
    listed: Agents = field(default_factory=dict)  # its files that a custom agent kept elsewhere names, as patterns

    @property
    def name(self) -> str:
        return f"{self.ref['owner']}/{self.ref['name']}"


@dataclass(frozen=True)
class Where:
    project: Project  # where the work happened
    opened: bool = True  # that is also where the agent was opened, so its steering and skills load
    others: tuple[Other, ...] = ()
    agent_repo: str = ""  # the custom agent's home, if it is known
    agent_unsure: bool = False  # it was found through the session that started this one, so what of it reached the agent isn't known
    same: tuple[str, ...] = ()  # further folders of the project's repository, such as worktrees
    root: Path | None = None  # set if paths are to be told from here, and not from the folder that was opened

    @property
    def name(self) -> str:
        return f"{self.project.ref['owner']}/{self.project.ref['name']}"

    def without(self, names: set[str]) -> Where:
        """As if nothing was known of these repositories."""
        return replace(self, others=tuple(o for o in self.others if o.name not in names), agent_repo="" if self.agent_repo in names else self.agent_repo)

    def places(self) -> dict[str, Any] | None:
        """For the session's own text, see timeline.py. None if the folder that was opened says it all."""
        if not self.others and not self.same and self.root is None:
            return None
        repos = [{"root": r, "name": o.name} for o in self.others for r in o.roots or (str(o.root),)]
        repos += [{"root": r, "name": ""} for r in self.same]
        agent = self.agent_repo if self.agent_repo != self.name else ""
        return {k: v for k, v in (("root", str(self.root) if self.root else ""), ("home", str(Path.home())), ("agent_repo", agent), ("repos", repos)) if v}
