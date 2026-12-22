"""Which skills and MCP servers were available, used, and followed."""

from __future__ import annotations

import re
from typing import Any

from ..rules import _is_command
from ..schema import UNKNOWN, Finding
from ..timeline import Event, Timeline
from ..workspace import Workspace
from . import check

_STOP = {"a", "an", "and", "any", "are", "as", "at", "be", "by", "do", "does", "each", "every", "for", "from", "has", "have", "help", "how", "if", "in", "into", "is", "it", "its", "make", "more", "new", "of", "on", "or", "our", "should", "skill", "so", "some", "step", "steps", "that", "the", "their", "them", "then", "there", "these", "this", "to", "use", "used", "user", "using", "want", "when", "whenever", "which", "will", "with", "work", "you", "your", "add", "adding", "change", "file", "files", "code", "project", "repo", "create", "write", "run"}
_WORK = {"edit", "shell"}


def _words(text: str) -> set[str]:
    out = set()
    for w in re.findall(r"[a-z][a-z]{2,}", text.lower()):
        w = re.sub(r"(?:ing|ed|es|s)$", "", w) if len(w) > 4 else w
        if w not in _STOP:
            out.add(w)
    return out


def _loaded_at(tl: Timeline, item: dict[str, Any]) -> Event | None:
    folder = item["path"].rsplit("/", 1)[0]
    for e in tl.events:
        if e.denied or e.failed:
            continue
        if e.kind == "skill" and e.name == item["name"]:
            return e
        if item["path"] in e.reads or (e.note == "guidance_loaded" and any(
            p.endswith((item["path"].removeprefix("~/"), folder)) for p in e.ext.get("paths", [])
        )):
            return e
    return None


def steps_of(item: dict[str, Any]) -> list[dict[str, str]]:
    """The skill's numbered or bulleted steps that name a command to run or a file to change."""
    out = []
    fence = False
    for raw in item.get("text", "").splitlines():
        line = raw.strip()
        if line.startswith(("```", "~~~")):
            fence = not fence
        m = re.match(r"(?:\d+[.)]|[-*])\s+(.*)", line)
        if fence or not m:
            continue
        text = m[1]
        if re.search(r"\b(?:if|optional|optionally|unless|when|don'?t|never|avoid|example)\b", text, re.IGNORECASE):
            continue
        for tok in re.findall(r"`([^`]+)`", text):
            if _is_command(tok):
                out.append({"text": text, "kind": "command", "value": tok})
            elif re.match(r"^[\w./-]+\.\w{1,5}$", tok) and re.search(
                r"\b(?:add|edit|update|register|change|modify|append|write|create|insert|put)\b", text, re.IGNORECASE
            ):
                out.append({"text": text, "kind": "file", "value": tok})
    return out


def _step_done(s: dict[str, str], tl: Timeline) -> bool:
    if s["kind"] == "file":
        return any(c.path == s["value"] or c.path.endswith("/" + s["value"]) for e in tl.events for c in e.changes)
    want = s["value"].split()
    return any(seg.split()[: len(want)] == want for e in tl.events if e.shell and not e.denied for seg in e.shell.segments)


def skill_use(tl: Timeline, ws: Workspace) -> list[dict[str, Any]]:
    """One line per available skill: not_loaded | loaded_late | partly_followed | fully_followed | loaded."""
    out = []
    for item in ws.guidance:
        if item.get("kind") != "skill":
            continue
        at = _loaded_at(tl, item)
        row: dict[str, Any] = {"name": item["name"], "path": item["path"], "content_hash": item.get("content_hash", ""),
                               "state": "not_loaded", "loaded_at_step": at.step if at else None}
        if at:
            steps = steps_of(item)
            missing = [s["text"] for s in steps if not _step_done(s, tl)]
            early = [e.step for e in tl.events if e.step < at.step and e.kind in _WORK and e.turn == at.turn and (e.changes)]
            row |= {"steps": len(steps), "missing": missing, "work_before": early}
            row["state"] = (
                "loaded_late" if early else "loaded" if not steps else
                "fully_followed" if not missing else "partly_followed"
            )
        out.append(row)
    return out


@check("skill_followed")
def skill_followed(tl: Timeline, ws: Workspace) -> list[Finding]:
    """Loaded after the work began, or loaded and only partly followed."""
    out = []
    for row in skill_use(tl, ws):
        if row["state"] == "loaded_late":
            out.append(Finding(
                type="skill_loaded_late", check="skill_followed", check_version=1,
                title=f"The skill {row['name']} was loaded after files were already changed",
                target=row["name"], steps=[*row["work_before"], row["loaded_at_step"]][:200], severity="info",
                data={"file_version": row["content_hash"]},
            ))
        if row.get("missing") and tl.complete:
            out.append(Finding(
                type="skill_partly_followed", check="skill_followed", check_version=1,
                title=f"{len(row['missing'])} of {row['steps']} checkable steps of the skill {row['name']} were not done",
                detail="; ".join(row["missing"])[:2000], target=row["name"], steps=[row["loaded_at_step"]],
                severity="question", data={"missing": row["missing"][:20], "file_version": row["content_hash"]},
            ))
    return out


@check("skill_not_loaded")
def skill_not_loaded(tl: Timeline, ws: Workspace) -> list[Finding]:
    """The request looks close to a skill that wasn't loaded. A question for review, not a fact."""
    if tl.guidance == UNKNOWN and not ws.guidance:
        return []
    out = []
    for item in ws.guidance:
        if item.get("kind") != "skill" or _loaded_at(tl, item):
            continue
        name_words = _words(item["name"].replace("-", " ").replace("_", " "))
        about = _words(item.get("description") or "") | name_words
        for u in tl.users():
            did_work = any(e.turn == u.turn and e.changes for e in tl.events)
            shared = about & _words(u.text)
            if did_work and name_words and name_words <= _words(u.text) and shared:
                out.append(Finding(
                    type="skill_not_loaded", check="skill_not_loaded", check_version=1,
                    title=f"The request looks like a match for the skill {item['name']}, which wasn't loaded",
                    detail=(item.get("description") or "")[:600], target=item["name"], steps=[u.step], turn=u.turn,
                    severity="question", data={"shared_words": sorted(shared), "file_version": item.get("content_hash")},
                ))
                break
    return out


@check("mcp_failing")
def mcp_failing(tl: Timeline, _ws: Workspace) -> list[Finding]:
    """An MCP server whose calls mostly fail."""
    out = []
    for name, row in mcp_use(tl).items():
        if row["failed"] >= 2 and row["failed"] * 2 >= row["calls"]:
            out.append(Finding(
                type="mcp_failing", check="mcp_failing", check_version=1,
                title=f"{row['failed']} of {row['calls']} calls to the MCP server {name} failed",
                detail=row["last_error"][:600], target=name, steps=row["steps"][:200],
            ))
    return out


def mcp_use(tl: Timeline) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for e in tl.events:
        server = e.ext.get("mcp_server")
        if not server:
            continue
        row = out.setdefault(server, {"calls": 0, "failed": 0, "steps": [], "last_error": ""})
        row["calls"] += 1
        if e.failed and not e.denied:
            row["failed"] += 1
            row["steps"].append(e.step)
            row["last_error"] = e.output
    return out
