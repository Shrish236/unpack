"""Makes uploads the way the laptop program does."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any

from tests.kiro_log import ROOT, SNAPSHOT, Log
from unpack_core.ai.summary import code_summary
from unpack_core.checks import check_versions, run_checks
from unpack_core.kiro_atif import convert_kiro_session
from unpack_core.timeline import build_timeline
from unpack_core.workspace import Workspace

_n = 0


def upload(log: Log, *, sid: str = "sess_test", snapshot: dict[str, Any] | None = SNAPSHOT, repo: str = "shop", owner: str = "acme",
           git: dict[str, str] | None = None, **change: Any) -> dict[str, Any]:
    global _n
    _n += 1
    meta = log.meta | {"id": sid}
    text = convert_kiro_session(session_meta=meta, lines=log.lines, guidance=snapshot, repo=git)
    tl = build_timeline(text)
    findings, _ = run_checks(tl, Workspace.from_snapshot(snapshot, {"make_targets": ["test"]}))
    guidance = [i for k in ("steering", "skills") for i in snapshot[k]] if snapshot else None
    return {
        "format": 1, "agent": "kiro", "revision": int(time.time() * 1000) + _n, "capture_mode": "full", "finished": True, "imported": False,
        "ai": "off", "repo": {"owner": owner, "name": repo, "default_branch": "main", "remote_url": None}, "session": text,
        "guidance": guidance, "commands": {"make": ["test"], "scripts": []}, "findings": [f.model_dump() for f in findings],
        "summary": code_summary(tl, findings).model_dump(), "versions": {"cli": "0.2.0", "checks": check_versions()},
    } | change


def days_ago(n: float) -> str:
    """The repository page looks at recent weeks only, so a test with a fixed date would fail some day."""
    return (datetime.now(UTC) - timedelta(days=n)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def rule_break(at: str = "", model: str = "m-1") -> Log:
    """A session in which the agent runs pytest directly, against the written rule."""
    log = Log()
    log.meta |= {"createdAt": at or days_ago(3), "modelId": model}
    return (log.user("Check the tests").steering().sh("pytest -q", "3 passed").say("They pass.").end())


def clean(at: str = "", model: str = "m-1") -> Log:
    log = Log()
    log.meta |= {"createdAt": at or days_ago(3), "modelId": model}
    return log.user("Check the tests").steering().sh("make test", "3 passed").say("They pass.").end()


async def send(laptop: Any, body: dict[str, Any], sid: str = "sess_test") -> Any:
    return await laptop.put(f"/api/v1/sessions/{sid}", json=body)


assert ROOT
