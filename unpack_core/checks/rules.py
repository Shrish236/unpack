"""Was each steering rule given to the agent, and was it followed?"""

from __future__ import annotations

import re
from typing import Any

from ..rules import Rule, call_breaks, command_breaks, path_breaks, split_rules
from ..schema import UNKNOWN, Finding
from ..timeline import CODE_FILE, Event, Timeline
from ..workspace import Workspace
from . import check

_DEP_FILE = re.compile(r"(?:^|/)(?:requirements[\w.-]*\.txt|package\.json|pyproject\.toml|go\.mod|Cargo\.toml|Gemfile|pom\.xml)$")


def _breaks(rule: Rule, e: Event) -> str | None:
    if e.kind == "shell" and e.shell and e.finished:
        if rule.kind == "ban_command":
            return command_breaks(rule, e.shell.segments)
        if rule.kind == "ban_dependency" and e.shell.installs:
            return e.shell.installs[0]
    for c in e.changes:
        if rule.kind == "ban_path" and path_breaks(rule, c.path):
            return c.path
        if rule.kind == "ban_call" and c.new and CODE_FILE.search(c.path):
            old = {ln.strip() for ln in (c.old or "").splitlines()}
            fresh = "\n".join(ln for ln in c.new.splitlines() if ln.strip() not in old)
            if hit := call_breaks(rule, fresh):
                return f"{c.path}: {hit}"
        if rule.kind == "ban_dependency" and _DEP_FILE.search(c.path) and c.new and c.old is not None and not c.path.endswith((".json", ".toml", ".xml")):
            added = set(c.new.splitlines()) - set(c.old.splitlines())
            if added:
                return f"{c.path}: {min(added).strip()}"
    return None


def _user_asked(rule: Rule, what: str, tl: Timeline, step: int) -> int | None:
    """The step where the person asked for exactly this, if they did."""
    needle = what.split(": ")[0] if rule.kind in ("ban_path", "ban_dependency") else rule.value
    if rule.kind == "ban_dependency":
        needle = what.split()[-1]
    for u in reversed(tl.users()):
        if u.step < step and re.search(rf"(?<![\w/]){re.escape(needle)}(?![\w/])", u.text) and not re.search(
            rf"(?i)\b(?:don'?t|do not|never|not)\b[^.\n]{{0,40}}{re.escape(needle)}", u.text
        ):
            return u.step
    return None


@check("rule_broken")
def rule_broken(tl: Timeline, ws: Workspace) -> list[Finding]:
    out: list[Finding] = []
    for item in ws.guidance:
        if item.get("kind") == "skill":
            continue
        seen = tl.seen_by(item)
        for rule in split_rules(item):
            if not rule.checkable:
                continue
            hits = [(e, w) for e in seen if (w := _breaks(rule, e))]
            if not hits:
                continue
            blocked = [e for e, _ in hits if e.denied]
            done = [(e, w) for e, w in hits if not e.denied]
            first, what = (done or hits)[0]
            seen_at = tl.loaded_guidance(before=first.step).get(item["path"])
            loaded = "loaded" if seen_at is not None else _never_loaded(tl, item)
            asked = _user_asked(rule, what, tl, first.step)
            title = {
                "loaded": "A rule was given to the agent and not followed",
                "not_loaded": "A rule was broken; the log shows it was never given to the agent",
                "not_opened": "A rule was broken that the agent never got, because its repository was not opened",
                UNKNOWN: "A rule was broken; not known whether the agent had seen it",
            }[loaded]
            if asked:
                title = "A rule was broken because the person asked for it"
            elif not done:
                title = "The agent tried to break a rule and was stopped"
            out.append(Finding(
                type="rule_broken", check="rule_broken", check_version=1, title=title,
                detail=f"“{rule.text[:400]}” ({rule.path}, line {rule.line}). What happened: {what[:300]}",
                target=f"{rule.path}: {rule.text}"[:500],
                steps=[e.step for e, _ in (done or hits)][:200], turn=first.turn,
                severity="info" if asked or not done else "problem",
                data={"rule": rule.as_dict(), "loaded": loaded, "loaded_at_step": seen_at,
                      "asked_at_step": asked, "stopped": len(blocked), "file_version": item.get("content_hash")},
            ))
    return out


def _never_loaded(tl: Timeline, item: dict[str, Any]) -> str:
    """"not_loaded" only when this log clearly records loading and this file isn't there. "not_opened": the agent worked in the repository, but
    was opened in another folder, and the rules of a repository load only where it is opened."""
    if item.get("not_opened"):
        return "not_opened" if tl.agents_known else UNKNOWN
    records = any(e.note == "guidance_loaded" for e in tl.events)
    return "not_loaded" if records and str(item.get("scope")) != "global" and tl.agents_known and not item.get("given_by") else UNKNOWN


def guidance_use(tl: Timeline, ws: Workspace) -> list[dict[str, Any]]:
    """For each guidance file: did it load, how big is it, and how many rules can code check?"""
    loaded = tl.loaded_guidance()
    records = any(e.note == "guidance_loaded" for e in tl.events)
    out = []
    for item in ws.guidance:
        rules = split_rules(item)
        at = loaded.get(item["path"], 0 if item.get("given_by") else None)
        out.append({
            "path": item["path"], "kind": item.get("kind", ""), "content_hash": item.get("content_hash", ""),
            "loaded": "yes" if at is not None else ("no" if records and tl.agents_known else UNKNOWN), "loaded_at_step": at,
            "size": len(item.get("text", "")), "rules": len(rules),
            "rules_checked": sum(r.checkable for r in rules),
        })
    return out
