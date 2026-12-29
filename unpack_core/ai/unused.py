"""Tier 2 also says which skills the agent should have loaded and did not.

The fixed check (checks/skills.py) compares words and commands, so it can't tell that "ship it" is a deployment. Here AI gets the name and the description
of every skill that was there and not loaded. What it names is only a question: a review that sees the skill's text has to agree."""

from __future__ import annotations

import re
from typing import Any

from ..checks.skills import available_unused
from ..schema import Finding
from ..timeline import Timeline
from ..workspace import Workspace
from . import as_data

LISTED = 40  # skills
EACH = 300  # characters of one description
MOST = 3  # skills named in one session
CHECK = "ai_unused_skill"
WORK = ("shell", "edit", "tool", "search", "read")

FORM = ',\n "unused_skills": [{"skill": "S number", "why": "which part of the work the skill covers, one sentence", "events": [E numbers where the agent did that work]}]'

ASK = """
- "unused_skills": the agent could have loaded each skill under "Skills that were not loaded", and did not. Go through that list one by one. Name a skill if
  its description covers a main part of the work that the agent then did by itself, also when the person used other words for it ("ship it" is a deployment).
  Leave out a skill that only shares a topic or a word with the work, and one that the person didn't want. Usually empty."""


def candidates(tl: Timeline, ws: Workspace, findings: list[Finding]) -> list[dict[str, Any]]:
    """The skills to ask about: without those that the fixed check has asked about already, and only if any work was done."""
    if not any(e.kind in WORK and e.finished and not e.denied for e in tl.events):
        return []
    asked = {f.data.get("file") for f in findings if f.type == "skill_not_loaded"}
    return [i for i in available_unused(tl, ws) if i["path"] not in asked and (i.get("description") or "").strip()][:LISTED]


def listed(items: list[dict[str, Any]]) -> str:
    rows = [f"S{n} {i['name']}: {' '.join(i['description'].split())[:EACH]}" for n, i in enumerate(items, 1)]
    return "\nSkills that were not loaded:\n" + as_data("\n".join(rows), LISTED * (EACH + 80))


def read_unused(raw: Any, items: list[dict[str, Any]], tl: Timeline, shown: set[int]) -> list[Finding]:
    """Those with an event that shows the work. Not reviewed yet."""
    out: dict[str, Finding] = {}
    work = {e.step: e for e in tl.events if e.kind in WORK and e.finished and not e.denied and e.turn not in tl.copied_turns}
    for x in raw if isinstance(raw, list) else []:
        m = re.fullmatch(r"S?(\d+)", str(x.get("skill") or "").strip()) if isinstance(x, dict) else None
        if not m or not 1 <= int(m[1]) <= len(items):
            continue
        why = " ".join(str(x.get("why") or "").split())[:500]
        events = x.get("events")
        steps = sorted({int(n[1]) for v in (events if isinstance(events, list) else []) if (n := re.fullmatch(r"E?(\d+)", str(v).strip()))} & shown & set(work))
        if not why or not steps:
            continue
        i = items[int(m[1]) - 1]
        out[i["path"]] = Finding(
            type="skill_not_loaded", check=CHECK, check_version=1, title=f"The agent did work that the skill {i['name']} covers, without loading it"[:300],
            detail=re.sub(r"\bS\d+\b", "The skill", why), target=i["name"], steps=steps[:20], turn=work[steps[0]].turn, severity="question", confidence="ai_review",
            data={"file": i["path"], "file_version": i.get("content_hash"), "match": "ai"})
    return list(out.values())[:MOST]
