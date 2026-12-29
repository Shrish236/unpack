"""Tier 2 also says which of the rules and skills that were loaded had nothing to do with the session.

One session proves little, so each is only a small note. The server counts them, and points at a file that is loaded again and again
without need. Short files cost next to nothing and are left out."""

from __future__ import annotations

import re
from typing import Any

from ..checks.loading import loaded_at
from ..schema import Finding
from ..timeline import Timeline
from ..workspace import Workspace
from . import as_data

SMALL = 600  # characters
MOST = 12  # files
CHECK = "loaded_unneeded"
TOKEN = 4  # characters of ordinary text, about

FORM = ',\n "unneeded": [{"file": "F number", "why": "what the file is about, and why this session had nothing to do with that, one sentence"}]'

ASK = """
- "unneeded": files under "Loaded files" whose whole subject has nothing to do with this session: another part of the code, another tool, another kind
  of work. Usually empty. Never list a file with general rules (style, safety, how to test or to commit, what the project is), a file that
  could have helped with any part of the work, or one that you are not sure about. That the agent didn't follow a file does not make it unneeded."""


def candidates(tl: Timeline, ws: Workspace, findings: list[Finding]) -> list[dict[str, Any]]:
    """The larger files that the agent was given, without those that code can tell were of use. The largest first."""
    named = {f.target for f in findings} | {str((f.data.get("rule") or {}).get("path")) for f in findings if isinstance(f.data.get("rule"), dict)}
    out = [i for i in ws.guidance if i.get("kind") in ("steering", "skill") and len(i.get("text") or "") >= SMALL
           and not i.get("not_opened") and loaded_at(tl, i) and not {i["path"], i.get("name")} & named and not _used(tl, i)]
    return sorted(out, key=lambda i: (-len(i["text"]), i["path"]))[:MOST]


def _used(tl: Timeline, item: dict[str, Any]) -> bool:
    """A command or file that the text names in backticks turned up in the session."""
    names = {n.strip() for n in re.findall(r"`([^`\n]{4,200})`", item["text"])}
    if not names:
        return False
    commands = [" ".join(e.command.split()) for e in tl.events if e.kind == "shell"]
    files = {p for e in tl.events for p in [*e.reads, *(c.path for c in e.changes)] if p != item["path"]}
    return any(re.search(rf"(?<![\w./-]){re.escape(n)}(?![\w./-])", c) for n in names for c in commands) or any(
        f == n or f.endswith("/" + n) or ("/" in n and f.startswith(n.rstrip("/*") + "/")) for n in names for f in files)


def listed(items: list[dict[str, Any]]) -> str:
    rows = []
    for n, i in enumerate(items, 1):
        heads = re.findall(r"(?m)^#{1,3} +(.+)$", i["text"])
        gist = ". ".join(x for x in (i.get("description") or "", "; ".join(heads[:8]), " ".join(re.sub(r"(?m)^#.*$", "", i["text"]).split())[:200]) if x)
        rows.append(f"F{n} {i['path']}: {gist[:500]}")
    return "\nLoaded files:\n" + as_data("\n".join(rows), 8000)


def read_unneeded(raw: Any, items: list[dict[str, Any]]) -> list[Finding]:
    out: dict[str, Finding] = {}
    for x in raw if isinstance(raw, list) else []:
        m = re.fullmatch(r"F?(\d+)", str(x.get("file") or "").strip()) if isinstance(x, dict) else None
        why = " ".join(str(x.get("why") or "").split())[:500] if m else ""
        if not m or not why or not 1 <= int(m[1]) <= len(items):
            continue
        i = items[int(m[1]) - 1]
        size = len(i["text"])
        out[i["path"]] = Finding(
            type="loaded_unneeded", check=CHECK, check_version=1, title=f"{i['path']} was loaded and not needed"[:300], target=i["path"][:500],
            detail=f"{re.sub(r'F[0-9]+', 'The file', why)} It took about {max(100, round(size // TOKEN, -2)):,} tokens of the agent's context.", severity="info",
            confidence="ai_review", data={"file": i["path"], "file_version": i.get("content_hash", ""), "loads": i.get("loads", ""),
                                          "scope": i.get("scope", ""), "given_by": i.get("given_by", ""), "size": size})
    return list(out.values())
