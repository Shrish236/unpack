"""Which skills and MCP servers were available, used, and followed."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from ..guidance import explain
from ..rules import _is_command
from ..schema import UNKNOWN, Finding
from ..timeline import Event, Timeline
from ..workspace import Workspace
from . import check
from .loading import loaded_at

_STOP = {"a", "an", "and", "any", "are", "as", "at", "be", "by", "do", "does", "each", "every", "for", "from", "has", "have", "help", "how", "if", "in", "into", "is", "it", "its", "make", "more", "new", "of", "on", "or", "our", "should", "skill", "so", "some", "step", "steps", "that", "the", "their", "them", "then", "there", "these", "this", "to", "use", "used", "user", "using", "want", "when", "whenever", "which", "will", "with", "work", "you", "your", "add", "adding", "change", "file", "files", "code", "project", "repo", "create", "write", "run"}
_WORK = {"edit", "shell"}


def _words(text: str) -> set[str]:
    out = set()
    for w in re.findall(r"[a-z][a-z]{2,}", text.lower()):
        w = re.sub(r"(?:ing|ed|es|s)$", "", w) if len(w) > 4 else w
        if w not in _STOP:
            out.add(w)
    return out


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


def _by_description(item: dict[str, Any]) -> bool:
    return item.get("kind") == "skill" or item.get("loads") == "on_description"


def skill_use(tl: Timeline, ws: Workspace) -> list[dict[str, Any]]:
    """One line per skill, and per steering file that loads by its description:
    never_loads | not_loaded | given | loaded_late | partly_followed | fully_followed | loaded."""
    out = []
    for item in ws.guidance:
        if not _by_description(item):
            continue
        at = loaded_at(tl, item)
        if (item.get("loads") == "on_request" or item.get("not_opened")) and not at:
            continue  # this session's agent was not told about it, as far as anyone knows
        afar = {"file": item["path"]} if item.get("repo") else {}  # tells which repository the skill is from
        row: dict[str, Any] = {"afar": afar, "name": item["name"], "path": item["path"], "content_hash": item.get("content_hash", ""),
                               "state": "never_loads" if item.get("loads") == "never" else "not_loaded", "why": explain(item),
                               "loaded_at_step": at.step if at else None}
        if item.get("given_by"):  # in full and in every session, so it may have nothing to do with this one
            row |= {"state": "given", "why": "", "loaded_at_step": None}
        elif at:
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


@check("skill_followed", 2)
def skill_followed(tl: Timeline, ws: Workspace) -> list[Finding]:
    """Loaded after the work began, or loaded and only partly followed."""
    out = []
    for row in skill_use(tl, ws):
        if row["state"] == "loaded_late":
            out.append(Finding(
                type="skill_loaded_late", check="skill_followed", check_version=2,
                title=f"The skill {row['name']} was loaded after files were already changed",
                target=row["name"], steps=[*row["work_before"], row["loaded_at_step"]][:200], severity="info",
                data={"file_version": row["content_hash"]} | row["afar"],
            ))
        if row.get("missing") and tl.complete:
            out.append(Finding(
                type="skill_partly_followed", check="skill_followed", check_version=2,
                title=f"{len(row['missing'])} of {row['steps']} checkable steps of the skill {row['name']} were not done",
                detail="; ".join(row["missing"])[:2000], target=row["name"], steps=[row["loaded_at_step"]],
                severity="question", data={"missing": row["missing"][:20], "file_version": row["content_hash"]} | row["afar"],
            ))
    return out


# Too common in descriptions to say what a skill is about.
_WEAK = _STOP | {_w for _w in ("ask", "asked", "call", "check", "correct", "data", "default", "detail", "example", "fix", "follow", "follows", "guide", "guidelines", "handle",
                              "instructions", "need", "needs", "page", "part", "process", "request", "requests", "right", "rules", "set", "start", "task", "test", "tests",
                              "thing", "time", "type", "update", "way", "whole", "not", "before", "after", "about", "please", "can", "could", "would", "get", "one", "two", "all",
                              "also", "only", "other", "but", "was", "were", "been", "chang", "changed", "standard", "standards")}
_EVERYDAY = re.compile(r"(?:git (?:add|status|diff|log|commit|push|pull|checkout|switch|branch|fetch|show)|(?:npm|yarn|pnpm|bun|pip3?|uv) (?:install|i|ci|add|sync))\b"
                       r"|(?:ls|cd|cat|echo|grep|rg|find|mkdir|cp|mv|rm|touch|head|tail|sed|pwd|export|source)\b")
_QUESTION = re.compile(r"(?i)\W*(?:how|what|why|where|which|who|when|is|are|does|do|did)\b")
MOST = 5  # of these questions in one session


def commands_of(item: dict[str, Any]) -> list[str]:
    """What the skill tells the agent to run: the fixed start of each command, of at least two words. Everyday ones say nothing about a skill."""
    text = item.get("text") or ""
    found = re.findall(r"(?<!`)`([^`\n]+)`(?!`)", text)
    for block in re.findall(r"(?ms)^[ \t]*(?:```|~~~)[^\n]*\n(.*?)^[ \t]*(?:```|~~~)", text):
        found += block.splitlines()
    out = []
    for c in found:
        start: list[str] = []
        for word in c.strip().removeprefix("$ ").split():
            if not re.fullmatch(r"[\w./:@][\w./:@-]*", word):
                break  # an option, a value in quotes or a gap to fill in: they differ from run to run
            start.append(word)
        if len(start) > 1 and not _EVERYDAY.match(want := " ".join(start)):
            out.append(want)
    return list(dict.fromkeys(out))


def available_unused(tl: Timeline, ws: Workspace) -> list[dict[str, Any]]:
    """What the agent could have loaded by its description, and did not. Empty when nobody knows what it was offered."""
    if not tl.agents_known or (tl.guidance == UNKNOWN and not ws.guidance):
        return []
    return [i for i in ws.guidance if _by_description(i) and not i.get("not_opened") and i.get("loads") not in ("never", "on_request") and not loaded_at(tl, i)]


def _about(item: dict[str, Any]) -> set[str]:
    return _words(f"{item['name'].replace('-', ' ').replace('_', ' ')} {item.get('description') or ''}") - _WEAK


def _did_work(e: Event) -> bool:
    return bool(e.changes) or (e.kind in ("shell", "tool") and e.finished and not e.denied)


@check("skill_not_loaded", 3)
def skill_not_loaded(tl: Timeline, ws: Workspace) -> list[Finding]:
    """The request fits the name or the description of a skill that wasn't loaded, or the agent ran the skill's commands by itself.
    A question for review, not a fact."""
    items = available_unused(tl, ws)
    if not items:
        return []
    # A word or a command that other files have too doesn't point to this one.
    abouts = {i["path"]: _about(i) for i in ws.guidance if _by_description(i)}
    others = {i["path"]: commands_of(i) for i in ws.guidance}
    ran = [(e, seg) for e in tl.events if e.shell and not e.denied and not e.is_test for seg in e.shell.segments]
    users = [u for u in tl.users() if u.turn not in tl.copied_turns]
    found: list[tuple[float, Finding]] = []
    for item in items:
        path, name = item["path"], item["name"]
        name_words = _words(name.replace("-", " ").replace("_", " "))
        about = abouts[path] - {w for p, words in abouts.items() if p != path for w in words}
        best: tuple[float, str, Event, list[int], dict[str, Any]] | None = None
        own = [c for c in commands_of(item) if not any(c in cs for p, cs in others.items() if p != path)]
        hits = {c: e.step for c in own for e, seg in reversed(ran) if (seg + " ").startswith(c + " ")}
        if hits:
            first = min(hits.values())
            asked = next((u for u in reversed(users) if u.step < first), None)
            if asked and (len(hits) > 1 or len(own) == 1 or any(about & _words(u.text) for u in users)):
                best = (2, f"The agent ran {_listed(hits)} by itself, without the skill {name} that describes it", asked, sorted(set(hits.values())),
                        {"match": "commands", "commands": sorted(hits)})
        for u in users if best is None else []:
            work = [e for e in tl.events if u.turn <= e.turn <= u.turn + 1 and e.step > u.step and _did_work(e)]
            if not work or (_QUESTION.match(u.text) and not any(e.changes for e in work)):
                continue
            said = _words(u.text)
            # One word alone, such as "review", says little: then a file must have changed, or the description must fit too.
            if name_words and name_words <= said and (len(name_words) > 1 or (about - name_words) & said or any(e.changes for e in work)):
                best = (3, f"The request looks like a match for the skill {name}, which wasn't loaded", u, [], {"match": "name", "shared_words": sorted(name_words)})
                break
            shared = about & said
            share = len(shared) / len(about) if about else 0
            # A long message holds many words by chance.
            if len(shared) >= 2 and share >= (0.3 if len(said) <= 40 else 0.6) and (best is None or share > best[0]):
                best = (share, f"The request looks like a match for the description of the skill {name}, which wasn't loaded", u, [],
                        {"match": "description", "shared_words": sorted(shared)})
        if best is not None:
            score, title, u, steps, data = best
            found.append((score, Finding(
                type="skill_not_loaded", check="skill_not_loaded", check_version=3, title=title[:300], detail=(item.get("description") or "")[:600], target=name,
                steps=[u.step, *steps][:200], turn=u.turn, severity="question", data={"file": path, "file_version": item.get("content_hash"), **data},
            )))
    return [f for _, f in sorted(found, key=lambda x: -x[0])[:MOST]]


def _listed(commands: Iterable[str]) -> str:
    names = [f"`{c[:60]}`" for c in commands]
    return ", ".join(names[:2]) + (f" and {len(names) - 2} more" if len(names) > 2 else "")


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
