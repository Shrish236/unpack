"""Checks that find problems in a session with code alone.

A check is a function `(Timeline, Workspace) -> list[Finding]`. It reads only the shared timeline, so
it works for every agent that has a converter. `RELEASED` holds the checks that passed the scoring
rule (at least 90% right on at least 10 unseen examples); the rest are shown as experimental.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from ..schema import Finding
from ..timeline import Timeline
from ..workspace import Workspace

logger = logging.getLogger(__name__)

Check = Callable[[Timeline, Workspace], list[Finding]]
CHECKS: dict[str, tuple[int, Check]] = {}
RELEASED: set[str] = set()


def check(name: str, version: int = 1) -> Callable[[Check], Check]:
    def _add(fn: Check) -> Check:
        CHECKS[name] = (version, fn)
        return fn
    return _add


def run_checks(tl: Timeline, ws: Workspace | None = None) -> tuple[list[Finding], dict[str, str]]:
    """Every finding, plus the name and error of any check that broke. One bad check stops nothing."""
    ws = ws or Workspace()
    found: list[Finding] = []
    errors: dict[str, str] = {}
    for name, (_version, fn) in CHECKS.items():
        try:
            found += fn(tl, ws)
        except Exception as exc:
            logger.exception("check %s failed", name)
            errors[name] = type(exc).__name__
    # Turns copied from an earlier session (after a rewind) are counted there, not here.
    copied = {e.step for e in tl.events if e.turn in tl.copied_turns}
    if copied:
        found = [f for f in found if not f.steps or not set(f.steps) <= copied]
    found.sort(key=lambda f: (f.steps[:1] or [0], f.type))
    return found, errors


def check_versions() -> dict[str, int]:
    return {name: version for name, (version, _fn) in CHECKS.items()}


from . import (  # noqa: F401  (registers the checks)
    failures,
    limits,
    loading,
    rework,
    rules,
    skills,
    suggestions,
)
