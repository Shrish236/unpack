"""Whether steering and skill files can load, and whether they did when they should have.

Every agent's converter says how a file is meant to load (see guidance.py), and the log says what was loaded."""

from __future__ import annotations

from typing import Any

from ..guidance import NO_PROBLEM, covers, explain, top_folder_only
from ..schema import Finding
from ..timeline import Event, Timeline
from ..workspace import Workspace
from . import check


def loaded_at(tl: Timeline, item: dict[str, Any]) -> Event | None:
    """The first event with which the agent got this file."""
    if item.get("given_by"):  # by the custom agent's own file, which the log doesn't note
        return tl.events[0] if tl.events else None
    path = item["path"]
    folder = path.rsplit("/", 1)[0] if item.get("kind") == "skill" else None
    for e in tl.events:
        if e.denied or e.failed or not e.finished:
            continue
        if e.loaded_path:  # the log names the file, so names need not be compared
            if e.loaded_path == path:
                return e
            continue
        if e.kind == "skill" and e.name == item.get("name") and item.get("loads") != "never":
            return e
        if path in e.reads or (e.note == "guidance_loaded" and any(tl.relative(p) in (path, folder) for p in e.ext.get("paths", []))):
            return e
    return None


def _finding(kind: str, check_name: str, item: dict[str, Any], title: str, **more: Any) -> Finding:
    more["data"] = {"file": item["path"], "file_version": item.get("content_hash", ""), "loads": item.get("loads", "")} | more.get("data", {})
    return Finding(type=kind, check=check_name, check_version=1, title=title[:300], target=item["path"][:500], **more)


@check("guidance_setup")
def guidance_setup(tl: Timeline, ws: Workspace) -> list[Finding]:
    """A file the agent can never get, or gets at the wrong times, because of how it is written."""
    out = []
    for item in ws.guidance:
        if item.get("not_opened"):
            continue  # nobody tried to load it
        why = explain(item)
        never = item.get("loads") == "never"
        if not why or item["problem"] in NO_PROBLEM or (never and loaded_at(tl, item)):  # the log shows that the agent did get it
            continue
        own = str(item.get("scope")) == "global"  # a personal file is not the repository's problem
        out.append(_finding(
            "guidance_never_loads" if never else "guidance_wrong_mode", "guidance_setup", item,
            f"{item['path']} can never load" if never else f"{item['path']} loads every time, which is probably not meant",
            detail=f"The reason: {why}. The agent gives no warning about this."[:2000],
            severity="info" if own or item["problem"] in ("no_mode", "not_mentioned") else "problem", data={"problem": item["problem"]},
        ))
    return out


@check("guidance_not_given")
def guidance_not_given(tl: Timeline, ws: Workspace) -> list[Finding]:
    """The file should have loaded in this session, and the log shows that it didn't."""
    if not tl.agents_known or not any(e.note == "guidance_loaded" for e in tl.events):
        return []  # it isn't known what this agent gets, this log doesn't record loading, or nothing was loaded at all
    out = []
    always = [i for i in ws.guidance if i.get("loads") == "always" and i.get("scope") == "workspace" and i.get("kind") == "steering"]
    always = [i for i in always if not i.get("given_by") and not i.get("not_opened")]
    given = {i["path"] for i in always if loaded_at(tl, i)}
    from_repo = {i.get("repo") for i in always if i["path"] in given}  # whether every opened folder loads is not known
    for item in always:
        if item.get("repo") in from_repo and item["path"] not in given and not item.get("came_later"):
            out.append(_finding("guidance_not_given", "guidance_not_given", item, f"{item['path']} should load every time, and was not loaded"))
    # Only the file tools trigger a pattern. A file seen through a shell command does not.
    def _touched(item: dict[str, Any]) -> list[tuple[Event, str]]:
        return [(e, p) for e in tl.seen_by(item, own_only=True) if e.kind in ("read", "edit") and e.finished and not e.failed and not e.denied
                for p in [*e.reads, *(c.path for c in e.changes)]]
    for item in ws.guidance:
        if item.get("loads") != "on_match" or item.get("came_later") or item.get("not_opened") or loaded_at(tl, item):
            continue
        touched = _touched(item)
        patterns = item.get("patterns") or []
        if hit := next(((e, p) for e, p in touched if covers(patterns, p)), None):
            if tl.complete:
                out.append(_finding(
                    "guidance_not_given", "guidance_not_given", item, f"{item['path']} should load for {hit[1]}, and was not loaded",
                    steps=[hit[0].step], turn=hit[0].turn))
        elif missed := [(e, p) for e, p in touched if top_folder_only(patterns, p)]:
            out.append(_finding(
                "guidance_pattern_too_narrow", "guidance_not_given", item, f"The pattern of {item['path']} covers only the top folder",
                detail=f"The pattern {', '.join(patterns)} does not cover {missed[0][1]}. With `**/` in front it covers all folders."[:2000],
                steps=sorted({e.step for e, _ in missed})[:200], turn=missed[0][0].turn, data={"patterns": patterns}))
    return out


@check("guidance_load_failed")
def guidance_load_failed(tl: Timeline, _ws: Workspace) -> list[Finding]:
    """The agent asked for a skill or a steering file by name and did not get it."""
    out, seen = [], set()
    for e in tl.events:
        if e.kind == "skill" and e.failed and not e.denied and e.name not in seen:
            seen.add(e.name)
            out.append(Finding(
                type="guidance_load_failed", check="guidance_load_failed", check_version=1, title=f"The agent asked for {e.name[:200]} and could not load it",
                detail=e.output[:600], target=e.name[:500], steps=[e.step], turn=e.turn))
    return out
