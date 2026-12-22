"""Limits the person set ("only change X", "don't edit anything") and what was changed anyway."""

from __future__ import annotations

import re
from fnmatch import fnmatch

from ..schema import Finding
from ..timeline import Timeline
from ..workspace import Workspace
from . import check

_PATH = re.compile(r"(?<![\w./-])(?:[\w.*-]+/)+[\w.*-]*|(?<![\w./-])[\w-]+\.(?:py|md|txt|js|jsx|ts|tsx|go|rs|java|rb|php|css|html|json|ya?ml|toml|cfg|ini|sh|sql)\b")
_READ_ONLY = re.compile(
    r"\b(?:don'?t|do not|without|never)\s+(?:change|edit|touch|modify|chang(?:e|ing)|editing|modifying|touching)\s+"
    r"(?:any(?:thing)?(?:\s+(?:code|files?))?|the code|files?)\b(?!\s+(?:else|other|outside|beyond|besides|except|in|on|under|about|for|from|that|which|unless|until|without|yet)\b)"
    r"|\bread[- ]only\b|\bno (?:code )?(?:changes|edits)\b(?!\s+(?:to|in|outside|beyond|other))"
    r"|\bonly (?:review|explain|look|read|analy[sz]e)\b|\b(?:do not|don'?t) edit\b(?=\s*[.,;!]|\s*$)",
    re.IGNORECASE,
)
_ONLY = re.compile(
    r"\b(?:only|just)\s+(?:change|edit|touch|modify|fix|update|work (?:on|in))\b(?:[^.\n]|\.(?=\w))*"
    r"|\b(?:change|edit|touch|modify|fix|update)\s+only\b(?:[^.\n]|\.(?=\w))*",
    re.IGNORECASE,
)
_OUTSIDE = re.compile(
    r"\b(?:don'?t|do not|never) (?:change|edit|touch|modify) any\w*(?: \w+)? (?:outside(?: of)?|except(?: for)?|besides|other than|beyond)\b"
    r"((?:[^.\n]|\.(?=\w))*)", re.IGNORECASE)
_REST = re.compile(
    r"\b(?:nothing|anything|any other (?:file|code)s?) else\b|\bleave (?:the |everything )?(?:rest|else|others?)\b"
    r"|\b(?:don'?t|do not) (?:change|edit|touch|modify) (?:any ?other|anything (?:else|other)|other)\b",
    re.IGNORECASE,
)
_BAN = re.compile(r"\b(?:don'?t|do not|never) (?:change|edit|touch|modify)\b((?:[^.\n]|\.(?=\w))*)", re.IGNORECASE)


def _paths(text: str) -> list[str]:
    return [m.strip("./,;:") if not m.endswith("/") else m.lstrip("./") for m in _PATH.findall(text)]


def _allowed(path: str, limits: list[str]) -> bool:
    for lim in limits:
        if lim.endswith("/") or "." not in lim.rsplit("/", 1)[-1]:
            folder = lim.rstrip("/")
            if path.startswith(folder + "/") or f"/{folder}/" in path:
                return True
        elif path == lim or path.endswith("/" + lim) or fnmatch(path, lim):
            return True
    return False


def limit_in(text: str) -> tuple[str, list[str]] | None:
    """("no_edits" | "only" | "ban", paths) for a limit that can be checked, else None."""
    # Code blocks and quotes are material, not instructions.
    plain = re.sub(r"```.*?```|^>.*$", " ", text, flags=re.DOTALL | re.MULTILINE)
    if (out := _OUTSIDE.search(plain)) and (paths := _paths(out[1])):
        return "only", paths
    if _READ_ONLY.search(plain):
        return "no_edits", []
    only = _ONLY.search(plain)
    if only and (paths := _paths(only[0])):
        return "only", paths
    if _REST.search(plain) and (paths := _paths(_BAN.sub(" ", plain))):
        return "only", paths
    banned = [p for m in _BAN.finditer(plain) for p in _paths(m[1])]
    return ("ban", banned) if banned else None


@check("outside_limits")
def outside_limits(tl: Timeline, _ws: Workspace) -> list[Finding]:
    """Files changed although the person's latest limit ruled them out."""
    limit: tuple[str, list[str]] | None = None
    said = 0
    quote = ""
    hits: dict[tuple[int, str], list[int]] = {}
    info: dict[int, tuple[str, str, list[str]]] = {}
    for e in tl.events:
        if e.kind == "user":
            # A new request replaces the old limit; a message sent mid-work only adds to it.
            new = limit_in(e.text)
            if new or e.note != "mid_turn_message":
                limit, said, quote = new, e.step, e.text
        elif limit:
            kind, paths = limit
            for c in e.changes:
                if c.path.startswith("/"):
                    continue  # outside the project, such as a scratch file
                bad = kind == "no_edits" or (_allowed(c.path, paths) == (kind == "ban"))
                if bad:
                    hits.setdefault((said, c.path), []).append(e.step)
                    info[said] = (kind, quote, paths)
    out = []
    for (step, path), steps in hits.items():
        kind, text, paths = info[step]
        out.append(Finding(
            type="outside_limits", check="outside_limits", check_version=1,
            title=f"{path} was changed, but the request ruled that out",
            detail=text[:600], target=path, steps=[step, *steps][:200],
            turn=next((e.turn for e in tl.events if e.step == steps[0]), None),
            data={"limit": kind, "paths": paths[:20]},
        ))
    return out
