"""Two made-up repositories: `agent-hub` keeps a custom agent with its rules and skill, and `shop` is where it works."""

from __future__ import annotations

import gzip
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

from cli.runner import Runner
from cli.store import Store
from tests.kiro_log import Log

TEAM, RULES = "acme/agent-hub:.kiro/steering/team.md", ".kiro/steering/rules.md"
SKILL = "---\nname: {0}\ndescription: Use for {0}.\n---\n1. Run `make {0}`\n"
HUB = {".kiro/steering/team.md": "Never edit files in `legacy/`.\n", ".kiro/skills/deploy/SKILL.md": SKILL.format("deploy"), "Makefile": "check:\n\ttrue\n"}
SHOP = {RULES: "Never edit files in `gen/`.\n", ".kiro/skills/discount/SKILL.md": SKILL.format("discount"), "Makefile": "test:\n\tpytest\n",
        "src/a.py": "1\n", "gen/g.py": "1\n", "legacy/l.py": "1\n"}


def git_repo(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    for args in (["init", "-q"], ["remote", "add", "origin", f"https://github.com/acme/{root.name}.git"], ["add", "."],
                 ["-c", "user.name=a", "-c", "user.email=a@b.c", "commit", "-qm", "x"]):
        # An old commit: sessions from before Unpack was installed get the rules as they were in git at that time.
        subprocess.run(["git", *args], cwd=root, check=True, env=os.environ | {"GIT_COMMITTER_DATE": "2020-01-01T00:00:00Z", "GIT_AUTHOR_DATE": "2020-01-01T00:00:00Z"})
    return root


def agent(base: str = "") -> str:
    return json.dumps({"name": "fixer", "resources": [f"file://{base}.kiro/steering/team.md", f"skill://{base}.kiro/skills/**/SKILL.md"]})


def both(home: Path) -> tuple[Path, Path]:
    return git_repo(home / "agent-hub", HUB | {".kiro/agents/fixer.json": agent()}), git_repo(home / "shop", SHOP)


def personal(home: Path, hub: Path) -> None:
    """The agent's file lies in the home folder and names files of the hub."""
    (home / ".kiro/agents").mkdir(parents=True, exist_ok=True)
    (home / ".kiro/agents/fixer.json").write_text(agent(f"{hub}/"))


def work(root: Path, custom: str = "fixer") -> Log:
    """Changes three files in a repository, two of them against a rule, and runs its tests."""
    log = Log().user("Fix the price")
    for name in ("src/a.py", "gen/g.py", "legacy/l.py"):
        log.tool("str_replace", {"path": f"{root}/{name}", "oldStr": "1", "newStr": "2"})
    log.sh(f"cd {root} && make test", "1 passed").say("Done.").end()
    if custom:
        log.meta["agentMode"] = custom
    return log


def write(home: Path, opened: list[Path], log: Log, sid: str = "sess_1", **meta: Any) -> Path:
    folder = home / "kiro/sessions/k1" / sid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "session.json").write_text(json.dumps(log.meta | {"id": sid, "workspacePaths": [str(p) for p in opened]} | meta))
    (folder / "messages.jsonl").write_text("\n".join(log.lines) + "\n")
    return folder


def run(home: Path, folder: Path, settings: dict[str, Any] | None = None, **kw: Any) -> tuple[dict[str, Any] | None, Any]:
    """(what would be sent, the row in the laptop's store)."""
    store = Store()
    Runner(store, server="http://localhost:1", settings={"ai": False, **(settings or {})}, kiro_dir=home / "kiro", **kw).process(
        folder, (folder / "messages.jsonl").stat().st_size, time.time() - 5000)
    sent = store.rows("SELECT body FROM uploads WHERE session_id = ?", folder.name)
    return json.loads(gzip.decompress(sent[0]["body"])) if sent else None, store.rows("SELECT * FROM sessions WHERE id = ?", folder.name)[0]
