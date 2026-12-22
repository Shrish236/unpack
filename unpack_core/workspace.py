"""Facts about a repository that the session log does not hold: guidance text, make targets, scripts.

Read once per session on the laptop. File names stay on the laptop; only the guidance text that the
checks quoted is uploaded.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MAX_FILES = 20_000


@dataclass
class Workspace:
    """`None` always means "not known", never "none exist"."""

    guidance: list[dict[str, Any]] = field(default_factory=list)  # snapshot items, with their text
    make_targets: set[str] | None = None
    scripts: set[str] | None = None  # package.json scripts
    files: set[str] | None = None

    @classmethod
    def from_snapshot(cls, snapshot: dict[str, Any] | None, facts: dict[str, Any] | None = None) -> Workspace:
        snap, facts = snapshot or {}, facts or {}

        def _set(key: str) -> set[str] | None:
            return set(facts[key]) if facts.get(key) is not None else None

        return cls(
            guidance=[i for k in ("steering", "skills", "repo_docs") for i in snap.get(k, [])],
            make_targets=_set("make_targets"), scripts=_set("scripts"), files=_set("files"),
        )


def read_repo_facts(root: Path) -> dict[str, Any]:
    """Make targets, package scripts and file names of a git repository."""
    facts: dict[str, Any] = {"make_targets": None, "scripts": None, "files": None}
    for name in ("Makefile", "makefile", "GNUmakefile"):
        mk = root / name
        if mk.is_file():
            text = mk.read_text(encoding="utf-8", errors="replace")
            names = re.findall(r"^([A-Za-z0-9_.\-/ ]+):(?!=)", text, re.MULTILINE)
            facts["make_targets"] = sorted({t for n in names for t in n.split()})
            if re.search(r"^-?include\s|^[^\s:#]*%[^\s:]*:", text, re.MULTILINE):
                facts["make_targets"] = None  # more targets may exist than we can see
            break
    else:
        facts["make_targets"] = []
    try:
        pkg = json.loads((root / "package.json").read_text(encoding="utf-8"))
        facts["scripts"] = sorted(pkg.get("scripts") or {})
    except FileNotFoundError:
        facts["scripts"] = []
    except (OSError, ValueError, AttributeError):
        facts["scripts"] = None
    try:
        res = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=root, capture_output=True, text=True, timeout=10, check=True,
        )
        files = [f for f in res.stdout.split("\0") if f]
        facts["files"] = files if len(files) <= MAX_FILES else None
    except (OSError, subprocess.SubprocessError):
        pass
    return facts
