"""What a harness has to fill in, so that the runner can read its sessions without knowing which harness wrote them."""

from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from unpack_core.guidance import Agents

from .store import Store
from .where import Where

KINDS = ("steering", "skills", "repo_docs", "agent_docs")  # the lists of a snapshot of rules and skills


def outdated(item: dict[str, Any]) -> bool:
    """Noted by a version that didn't say how a file loads (before 0.2.2), or that didn't know every way to a nested skill (before 0.3.11)."""
    return "loads" not in item or item.get("problem") == "wrong_place"


@dataclass(frozen=True)
class Session:
    """One session as it was read from a log. `meta`, `lines` and `subs` are in the harness's own form; only its converter reads them."""

    id: str
    meta: dict[str, Any]
    lines: list[str]
    subs: dict[str, list[str]] = field(default_factory=dict)  # the log of each subagent
    places: tuple[str, ...] = ()  # the folders that were opened, the first one is where it started
    agent: str = ""  # the custom agent that it runs with now, or none
    created: float | None = None  # when it began, if the log says
    turns: int = 0  # finished ones


class Harness(ABC):
    id: str  # goes to the server with each session: small letters, digits, `-` and `_`
    name: str  # for people
    converter_version: int  # raise it to have this harness's sessions converted once more
    usage_unit: str  # what its usage is counted in

    @abstractmethod
    def log_places(self) -> list[Path]:
        """Where its logs are."""

    @abstractmethod
    def sessions(self) -> list[tuple[Path, int, float]]:
        """Every session with its log's size and time of last change. Cheap: no file is opened."""

    @abstractmethod
    def session_id(self, path: Path) -> str:
        """The harness's own id of the session at a path that `sessions` gave."""

    @abstractmethod
    def read(self, path: Path) -> Session | None:
        """The session with its subagents. None when it can't be read yet."""

    @abstractmethod
    def convert(self, session: Session, guidance: dict[str, Any] | None, repo: dict[str, Any]) -> str:
        """The session in the common format (ATIF)."""

    @abstractmethod
    def locate(self, path: Path, session: Session, agents_seen: list[str] | None) -> Where:
        """Which repositories it worked in."""

    @abstractmethod
    def started_by(self, session: Session) -> dict[str, Any]:
        """Who or what started it, as far as that is known."""

    @abstractmethod
    def guidance(self, root: Path, listed: Agents | None) -> dict[str, Any]:
        """The rules and skills that a repository has now."""

    @abstractmethod
    def guidance_at(self, root: Path, when: float, listed: Agents | None) -> dict[str, Any] | None:
        """Those that it had at a past time. None when that can't be known."""

    @abstractmethod
    def complete(self, snapshot: dict[str, Any]) -> bool:
        """Whether a snapshot kept by an earlier version has all that is noted today."""

    @abstractmethod
    def combine(self, where: Where, parts: dict[str, dict[str, Any]], agents_seen: list[str], cwd: str) -> dict[str, Any] | None:
        """What the agent was given, from the snapshots of the repositories that had a part (`parts`, by name)."""

    @abstractmethod
    def asker(self, store: Store, settings: dict[str, Any], *, imported: bool, stop: threading.Event) -> Callable[[str], str]:
        """`ask(prompt)` through the person's own sign-in, within their limit. It raises AIUnavailable when no question can be asked."""

    @abstractmethod
    def limits(self, settings: dict[str, Any]) -> str:
        """The limit and model of the AI, as text. A change ends the rest that follows a question that couldn't be asked."""

    @abstractmethod
    def models(self) -> dict[str, float | None]:
        """The AI models it offers, with their price where known. Empty if it doesn't say."""
