"""Kiro behind the interface in cli/adapter.py."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from cli.adapter import KINDS, Harness, Session, outdated
from cli.kiro.ai import DAILY_CREDITS, DEFAULT, KiroAI
from cli.kiro.given import combine, snapshot_at
from cli.kiro.origins import Origins
from cli.kiro.program import offered_models
from cli.kiro.sessions import get_kiro_home, read_session, session_logs, starter_places
from cli.kiro.where import locate
from cli.kiro.worktrees import Worktrees
from cli.store import Store
from cli.where import Where
from unpack_core.guidance import Agents
from unpack_core.kiro_atif import CONVERTER_VERSION, convert_kiro_session, rfc3339
from unpack_core.snapshot import capture_workspace_snapshot


class KiroHarness(Harness):
    id = "kiro"
    name = "Kiro"
    converter_version = CONVERTER_VERSION
    usage_unit = "credits"

    def __init__(self, kiro_dir: Path | None = None) -> None:
        self.kiro_dir = kiro_dir
        self.worktrees = Worktrees(kiro_dir)
        self.origins = Origins(kiro_dir)

    def log_places(self) -> list[Path]:
        return [get_kiro_home(self.kiro_dir) / "sessions"]

    def sessions(self) -> list[tuple[Path, int, float]]:
        return session_logs(self.kiro_dir)

    def session_id(self, path: Path) -> str:
        return path.name

    def read(self, path: Path) -> Session | None:
        if (read := read_session(path)) is None:
            return None
        meta, lines, subs = read
        try:
            created = datetime.fromisoformat(rfc3339(meta.get("createdAt"))).timestamp()
        except ValueError:
            created = None
        return Session(self.session_id(path), meta, lines, subs, tuple(str(p) for p in meta.get("workspacePaths") or [] if p),
                       str(meta.get("agentMode") or ""), created, sum('"turn_end"' in x for x in lines))

    def convert(self, session: Session, guidance: dict[str, Any] | None, repo: dict[str, Any]) -> str:
        return convert_kiro_session(session_meta=session.meta, lines=session.lines, sub_executions=session.subs, guidance=guidance, repo=repo)

    def locate(self, path: Path, session: Session, agents_seen: list[str] | None) -> Where:
        return locate(list(session.places), session.meta, session.lines, session.subs, self.worktrees,
                      lambda: starter_places(path, session.meta), agents_seen, self.kiro_dir)

    def started_by(self, session: Session) -> dict[str, Any]:
        return self.origins.of(session.id, session.meta)

    def guidance(self, root: Path, listed: Agents | None) -> dict[str, Any]:
        return capture_workspace_snapshot(root, listed=listed)

    def guidance_at(self, root: Path, when: float, listed: Agents | None) -> dict[str, Any] | None:
        return snapshot_at(root, when, listed)

    def complete(self, snapshot: dict[str, Any]) -> bool:
        return "agents" in snapshot and "own_agents" in snapshot and all(not outdated(i) for kind in KINDS for i in snapshot.get(kind, []))

    def combine(self, where: Where, parts: dict[str, dict[str, Any]], agents_seen: list[str], cwd: str) -> dict[str, Any] | None:
        return combine(where, parts, agents_seen, cwd)

    def asker(self, store: Store, settings: dict[str, Any], *, imported: bool, stop: threading.Event) -> Callable[[str], str]:
        limit = float(settings.get("daily_credits", DAILY_CREDITS))
        model = settings.get("analysis_model") or DEFAULT
        if not imported:
            return KiroAI(store, limit=limit, model=model, stop=stop)
        # Old sessions may use half of the day's credits, so that today's work is always reviewed.
        return KiroAI(store, limit=limit / 2, model=model, at_limit="old sessions may use half of today's credits, and have", stop=stop)

    def limits(self, settings: dict[str, Any]) -> str:
        return f"{settings.get('daily_credits', DAILY_CREDITS)} {settings.get('analysis_model')}"

    def models(self) -> dict[str, float | None]:
        return offered_models()
