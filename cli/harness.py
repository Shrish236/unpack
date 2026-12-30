"""Which agentic harnesses a person uses. Setup asks once; the runner reads the sessions of those that Unpack supports."""

from __future__ import annotations

import sys
from typing import Any

from . import paths

HARNESSES = {"kiro": "Kiro", "claude-code": "Claude Code", "other": "Another one"}
SUPPORTED = ("kiro",)  # those whose sessions can be read
NOT_YET = {"claude-code": "in progress: its sessions can't be read yet", "other": "planned"}


def chosen(settings: dict[str, Any] | None = None) -> list[str]:
    """Kiro where nothing was chosen, because it was the only one before there was a choice."""
    own = paths.load_config() if settings is None else settings
    named = own.get("harnesses")
    return [h for h in named if h in HARNESSES] if isinstance(named, list) and named else ["kiro"]


def names(of: list[str]) -> str:
    return ", ".join(HARNESSES[h] if h != "other" else "another harness" for h in of)


def save(picked: list[str]) -> None:
    paths.save_config(harnesses=[h for h in HARNESSES if h in picked])
    if waiting := [h for h in HARNESSES if h in picked and h not in SUPPORTED]:
        print(f"Unpack can't read the sessions of {names(waiting)} yet. Your choice is kept for the update that supports it.")
        if not set(picked) & set(SUPPORTED):
            print("Until then nothing is analysed on this computer. To add another harness: unpack harness kiro")


def pick(text: str) -> list[str]:
    """The harnesses behind `1`, `1,2` or `kiro`. Empty if a part of it is not in the list."""
    by = {str(n): key for n, key in enumerate(HARNESSES, 1)} | {key: key for key in HARNESSES}
    parts = text.lower().replace("claude code", "claude-code").replace(",", " ").split()
    return [by[p] for p in parts] if all(p in by for p in parts) else []


def ask() -> list[str]:
    """Asks in the terminal, also when the installer itself came through a pipe. Kiro where nobody can answer."""
    if not sys.stdout.isatty():
        return ["kiro"]
    try:
        terminal = open("/dev/tty", encoding="utf-8")  # noqa: SIM115
    except OSError:
        return ["kiro"]
    with terminal:
        print("\nWhich agentic harness do you use?")
        for n, (key, name) in enumerate(HARNESSES.items(), 1):
            print(f"  {n}  {name}" + (f" ({NOT_YET[key]})" if key in NOT_YET else ""))
        for _ in range(3):
            print("Type a number, or several such as 1,2. Enter takes Kiro: ", end="", flush=True)
            line = terminal.readline()
            if not line.strip():
                break
            if picked := pick(line):
                return picked
            print(f"Please type numbers from 1 to {len(HARNESSES)}.")
    return ["kiro"]
