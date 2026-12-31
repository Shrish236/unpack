"""The harnesses that Unpack knows, and those that are switched on."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from .adapter import Harness
from .kiro.harness import KiroHarness
from .store import FIRST_HARNESS

# id -> makes the harness; it takes another folder for the logs, or none for the usual one
KNOWN: dict[str, Callable[[Path | None], Harness]] = {KiroHarness.id: KiroHarness}


def known(log_dirs: dict[str, Path | None] | None = None) -> list[Harness]:
    return [make((log_dirs or {}).get(name)) for name, make in KNOWN.items()]


def switched_on(config: dict[str, Any]) -> set[str]:
    """`harnesses` of this machine's settings, or else the one chosen at the install."""
    return set(config.get("harnesses") or [config.get("harness") or FIRST_HARNESS])
