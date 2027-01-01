"""How a session was run, as far as this machine's other sessions and Kiro Crew's files show it.

Kiro notes workflow steps and runs without a window by itself. A script that starts sessions one after the other leaves only traces:
the same instructions again and again, and one session beginning as soon as the last one ended. They are measured here and judged later."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from unpack_core.kiro_atif import first_message, rfc3339

KEEP_SECONDS = 600
SHORT = 40  # a "continue" or "fix the tests" is the same in many sessions of a person


@dataclass
class _Session:
    places: tuple[str, ...]
    start: float
    end: float
    opening: str


def same_wording(text: str) -> str:
    """The start of a message without what a script fills in: numbers, paths, addresses and quoted names."""
    text = re.sub(r"https?://\S+|(?:[\w.~-]*/)+[\w.-]*|\"[^\"\n]*\"|'[^'\n]*'|`[^`\n]*`", " ", text[:2000])
    return " ".join(re.sub(r"[\W\d_]+", " ", text).lower().split())[:160]


def _time(v: Any) -> float:
    try:
        return datetime.fromisoformat(rfc3339(v)).timestamp()
    except ValueError:
        return 0.0


def crew_homes() -> list[Path]:
    from cli.kiro.sessions import get_kiro_home

    own = os.environ.get("KIROCREW_HOME")
    return [*([Path(own).expanduser()] if own else []), get_kiro_home() / "crew", Path.home() / ".kirocrew"]


def in_crew_home(path: Path) -> bool:
    return any(h == path or h in path.parents for h in crew_homes())


class Origins:
    def __init__(self, kiro_dir: Path | None = None) -> None:
        self.kiro_dir = kiro_dir
        self._lock = threading.Lock()  # several sessions are checked at the same time
        self._read_at = 0.0
        self._sessions: dict[str, _Session] = {}
        self._crew_runs: set[str] = set()

    def _read(self) -> None:
        if self._read_at and time.monotonic() - self._read_at < KEEP_SECONDS:
            return
        from cli.kiro.sessions import is_subagent, session_logs
        from cli.paths import is_internal_eval_path

        self._read_at, old, self._sessions = time.monotonic(), self._sessions, {}
        for folder, _, _ in session_logs(self.kiro_dir):
            try:
                meta = json.loads((folder / "session.json").read_text(encoding="utf-8", errors="replace"))
                places = tuple(str(p) for p in meta.get("workspacePaths") or [] if p)
                if is_subagent(meta) or any(is_internal_eval_path(p) for p in places):  # the agent started those, not a script
                    continue
                if folder.name in old and old[folder.name].opening:
                    opening = old[folder.name].opening
                else:
                    with (folder / "messages.jsonl").open(encoding="utf-8", errors="replace") as f:
                        opening = same_wording(first_message([line for line, _ in zip(f, range(30), strict=False)]))
            except (OSError, ValueError, AttributeError, TypeError):
                continue
            start = _time(meta.get("createdAt"))
            if start:
                self._sessions[folder.name] = _Session(places, start, max(start, _time(meta.get("lastModifiedAt"))), opening)
        self._crew_runs = set()
        for home in crew_homes():
            seen = 0
            for at, dirs, files in os.walk(home):
                seen += 1
                deep = len(Path(at).relative_to(home).parts)
                dirs[:] = [] if deep >= 5 or seen > 5000 else [d for d in dirs if d not in ("node_modules", ".git", ".venv")]
                if "state.json" in files:
                    try:
                        run = json.loads((Path(at) / "state.json").read_text(encoding="utf-8", errors="replace"))
                    except (OSError, ValueError):
                        continue
                    if isinstance(run, dict) and isinstance(run.get("session_id"), str):
                        self._crew_runs.add(run["session_id"])

    def of(self, sid: str, meta: dict[str, Any]) -> dict[str, Any]:
        """{"tool": "Kiro Crew", "tool_run": True, "same_instructions": 5, "right_after": 3, "at_once": 2}, each only where it was seen."""
        with self._lock:
            self._read()
            sessions, crew_runs = self._sessions, self._crew_runs
        out: dict[str, Any] = {}
        places = [Path(str(p)).expanduser() for p in meta.get("workspacePaths") or [] if p]
        if sid in crew_runs:
            out |= {"tool": "Kiro Crew", "tool_run": True}
        elif str(meta.get("agentMode") or "").lower().startswith("kirocrew") or any(in_crew_home(p) for p in places):
            out["tool"] = "Kiro Crew"
        me = sessions.get(sid)
        if me is None:
            return out
        others = [s for k, s in sessions.items() if k != sid]
        if len(me.opening) >= SHORT and (same := [s for s in others if s.opening == me.opening]):
            out["same_instructions"] = len(same)
        near = [s for s in others if s.places == me.places or (len(me.opening) >= SHORT and s.opening == me.opening)]
        gaps = [me.start - s.end for s in near if 0 <= me.start - s.end <= 60]
        if gaps:
            out["right_after"] = max(1, round(min(gaps)))
        if n := sum(s.start < me.end and me.start < s.end for s in near):
            out["at_once"] = n
        return out
