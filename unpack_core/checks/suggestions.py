"""Commands and files the final answer tells the person to use, which don't exist in the repo."""

from __future__ import annotations

import re

from ..schema import Finding
from ..timeline import Timeline
from ..workspace import Workspace
from . import check

_NEGATED = re.compile(
    r"(?i)\b(?:no|not|never|without|missing|doesn'?t|don'?t|isn'?t|aren'?t|can'?t|cannot|couldn'?t|deleted|removed|renamed)\b"
)
_CREATES = re.compile(
    r"(?i)\b(?:creat\w*|new|add(?:ing|ed)?|would|could|might|example|e\.g|such as|like|introduc\w*|generat\w*|writ\w*|output|if)\b"
)


def sentences(text: str) -> list[str]:
    plain = re.sub(r"```.*?```", "\n", text, flags=re.DOTALL)
    return [s for s in re.split(r"(?<=[.!?])\s+|\n+", plain) if s.strip()]


@check("impossible_suggestion")
def impossible_suggestion(tl: Timeline, ws: Workspace) -> list[Finding]:
    last = tl.final_answer()
    if last is None:
        return []
    ran = " \n".join(e.shell.clean for e in tl.events if e.shell)
    touched = {c.path for e in tl.events for c in e.changes}
    unsure = any(e.shell and not e.shell.understood for e in tl.events) or tl.subagents_changed_unknown
    missing: dict[str, str] = {}
    for s in sentences(last.text):
        if _NEGATED.search(s):
            continue
        for tool, known in (("make", ws.make_targets), ("npm run", ws.scripts), ("yarn run", ws.scripts), ("pnpm run", ws.scripts)):
            if known is None or unsure:
                continue
            for name in re.findall(rf"`(?:\$ )?{tool} ([\w:.-]+)[^`]*`", s):
                if name not in known and f"{tool} {name}" not in ran and "=" not in name:
                    missing[f"{tool} {name}"] = s
        if ws.files is not None and not unsure and not _CREATES.search(s):
            for p in re.findall(r"`((?:\.{0,2}/)?(?:[\w.-]+/)+[\w-]+(?:\.[\w-]+)*\.\w{1,5})(?::\d+)?`", s):
                clean = p.removeprefix("./")
                if clean.startswith(("/", "..")) or "//" in p:
                    continue
                if clean not in ws.files and clean not in touched and not any(f.endswith("/" + clean) for f in ws.files):
                    missing[clean] = s
    return [Finding(
        type="impossible_suggestion", check="impossible_suggestion", check_version=1,
        title=f"The answer suggests `{what}`, which doesn't exist in this repository", detail=s.strip()[:600],
        target=what, steps=[last.step], turn=last.turn, data={"quote": s.strip()[:600]},
    ) for what, s in missing.items()]
