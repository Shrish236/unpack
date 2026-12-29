"""What Unpack adds to ATIF, and the format of a check result ("finding").

ATIF v2.0 carries prompts, replies, tool calls, results, tokens and approvals. Everything it has no
place for lives under one extension name, `dev.unpack`. Missing data is the string "unknown" or is
left out, and is never guessed.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Literal

import atif
from pydantic import BaseModel, ConfigDict, Field

ATIF_VERSION = "ATIF-v2.0"
EXT = "dev.unpack"
FINDING_FORMAT = 1
UNKNOWN = "unknown"

Confidence = Literal["measured", "ai_review"]
# "wrong": the check misread the log. Such a result is kept, but it counts nowhere.
Verdict = Literal["real_problem", "justified", "not_enough_evidence", "not_reviewed", "wrong"]


class Cost(BaseModel):
    """What was spent, and what that figure means. Never presented as an exact saving."""

    model_config = ConfigDict(extra="forbid")
    credits: float | None = Field(default=None, ge=0)
    tokens: int | None = Field(default=None, ge=0)
    basis: Literal["upper_limit", "after_first_failure", "unknown"] = "unknown"


class Finding(BaseModel):
    """One result of one check. `steps` are ATIF step ids, so every result can be traced."""

    model_config = ConfigDict(extra="forbid")
    type: str = Field(pattern=r"^[a-z][a-z0-9_]{2,60}$")
    check: str = Field(max_length=60)
    check_version: int = Field(ge=1)
    title: str = Field(max_length=300)
    detail: str = Field(default="", max_length=2000)
    target: str = Field(default="", max_length=500)  # the command, file, rule or skill it is about
    steps: list[int] = Field(default_factory=list, max_length=200)
    turn: int | None = Field(default=None, ge=0)
    severity: Literal["problem", "info", "question"] = "problem"
    confidence: Confidence = "measured"
    cost: Cost = Field(default_factory=Cost)
    data: dict[str, Any] = Field(default_factory=dict)
    verdict: Verdict = "not_reviewed"
    verdict_reason: str = Field(default="", max_length=1000)
    cause: str = Field(default="", max_length=60)

    @property
    def key(self) -> str:
        """Stable id inside one session: the same problem keeps its key when analysed again."""
        raw = json.dumps([self.type, self.target, self.steps[:1]])
        return hashlib.sha256(raw.encode()).hexdigest()[:16]


def found_by(kind: str, confidence: str, check: str = "") -> Literal["check", "tier1", "tier2"]:
    """Fixed checks need no AI. Tier 1 judges them and looks for more in each turn; Tier 2 reads the whole session."""
    if confidence == "measured":
        return "check"
    return "tier2" if kind in ("drift", "human_correction") or check in ("ai_whole_session", "loaded_unneeded", "ai_unused_skill") else "tier1"


class WrongResult(BaseModel):
    """A result the agent stated, and a tool output that shows another one."""

    model_config = ConfigDict(extra="forbid")
    says: str = Field(max_length=400)
    shows: str = Field(max_length=400)
    said_in: int = Field(ge=0)
    shown_in: int = Field(ge=0)


class TurnNote(BaseModel):
    """What the reader of a session (Tier 1) noted about one turn."""

    model_config = ConfigDict(extra="forbid")
    turn: int = Field(ge=0)
    note: str = Field(default="", max_length=3000)
    trouble: str = Field(default="", max_length=1200)
    events: list[int] = Field(default_factory=list, max_length=30)
    wrong: list[WrongResult] = Field(default_factory=list, max_length=20)


class SessionSummary(BaseModel):
    """Tier 2. Code decides the outcome and numbers; AI may only add the sentences."""

    model_config = ConfigDict(extra="forbid")
    outcome: Literal["verified", "likely_done", "not_done", "unknown"] = "unknown"
    outcome_reason: str = Field(default="", max_length=500)
    goal: str = Field(default="", max_length=600)
    summary: str = Field(default="", max_length=2000)
    main_cause: str = Field(default="", max_length=600)
    written_by: Literal["code", "ai"] = "code"
    turns: int = 0
    credits: float | None = None
    duration_ms: int | None = None
    human_corrections: int = 0
    tool_calls: int = 0
    failed_tool_calls: int = 0
    files_changed: list[str] = Field(default_factory=list, max_length=500)
    context_peak_pct: float | None = None
    check_ideas: list[str] = Field(default_factory=list, max_length=5)
    started_by: Literal["person", "program", "unclear", ""] = ""  # empty: neither the log nor AI has said
    turn_notes: list[TurnNote] = Field(default_factory=list, max_length=5000)
    started_by_why: str = Field(default="", max_length=400)


class UnsupportedFormat(ValueError):
    """The session was written in a format this version can't read."""


def check_version(text: str) -> None:
    """Refuse sessions in a format we don't know."""
    first = text.split("\n", 1)[0]
    try:
        version = json.loads(first)["meta"]["schema_version"]
    except (ValueError, KeyError, TypeError) as exc:
        raise UnsupportedFormat("not an ATIF session: the first line has no schema_version") from exc
    if version != ATIF_VERSION:
        raise UnsupportedFormat(f"{version} is not supported by this version of Unpack ({ATIF_VERSION})")


def load_session(text: str) -> Any:
    """Read an ATIF session, refusing versions we don't know."""
    check_version(text)
    return atif.loads(text)


def problem_place(error: str) -> str:
    """Which field a validator message is about, without any value from the session."""
    rule = error.split(" ", 1)[0]
    m = re.search(r"\b(?:trajectory|step)(?:\.[a-z_]+|\[\d+\])+", error)
    return f"{rule} at {m[0]}" if m else rule


def validation_errors(text: str) -> list[str]:
    """Problems the official validator reports, as short lines. Empty when the session is valid."""
    out = []
    for f in atif.validate_bytes(text.encode("utf-8")):
        if f.severity == atif.Severity.ERROR:
            out.append(f"{f.rule_id} {f.message}".strip()[:300])
    return out
