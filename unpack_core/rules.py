"""Splits steering files into single rules and turns the checkable ones into tests.

Only rules whose meaning is clear are turned into tests. Everything else is kept and listed as
"can't be checked by code"; nothing is guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from fnmatch import fnmatch
from typing import Any

from .shell import _INSTALLS

_NEVER = r"(?:never|do not|don'?t|must not|mustn'?t|should not|shouldn'?t|avoid|no longer|cannot|may not)"
_PATHLIKE = re.compile(r"^(?:[\w.@*-]+/)+[\w.*-]*$|^[\w*-][\w.*-]*\.\w{1,6}$|^\.\w[\w.-]*$")
_CALL = re.compile(r"^([A-Za-z_][\w.]*)\(.*\)$")
_COMMANDS = {
    "make", "npm", "yarn", "pnpm", "npx", "bun", "pip", "pip3", "uv", "poetry", "pytest", "python", "python3", "go",
    "cargo", "git", "docker", "kubectl", "terraform", "mvn", "gradle", "node", "tox", "ruff", "black", "eslint",
    "jest", "vitest", "rm", "sed", "curl", "wget", "sudo", "alembic", "prettier", "mypy", "tsc", "helm", "aws",
}


@dataclass
class Rule:
    text: str
    path: str
    line: int
    kind: str = "other"  # ban_command | use_command | ban_path | ban_call | ban_dependency | other
    value: str = ""
    instead: str = ""

    @property
    def checkable(self) -> bool:
        return self.kind not in ("other", "use_command")

    def as_dict(self) -> dict[str, Any]:
        return {"text": self.text, "path": self.path, "line": self.line, "kind": self.kind, "value": self.value}


def split_rules(item: dict[str, Any]) -> list[Rule]:
    """One guidance file into rules. Text inside code blocks, tables and quotes is never a rule."""
    base = int(item.get("first_line") or 1)
    out: list[Rule] = []
    fence = ""
    para: list[str] = []
    para_line = 0

    def _flush() -> None:
        nonlocal para
        if para:
            for sentence in re.split(r"(?<=[.!;])\s+(?=[A-Z`])", " ".join(para)):
                if len(sentence.strip()) > 5:
                    out.append(_classify(Rule(sentence.strip(), item["path"], para_line)))
        para = []

    for n, raw in enumerate(item.get("text", "").splitlines()):
        line = raw.strip()
        mark = re.match(r"(```+|~~~+)", line)
        if mark:
            _flush()
            fence = "" if fence and line.startswith(fence) else fence or mark[1]
            continue
        if fence or not line or line.startswith(("#", ">", "|", "<!--")) or raw.startswith("    ") and not re.match(r"\s*(?:[-*+]|\d+[.)])\s", raw):
            _flush()
            continue
        bullet = re.match(r"(?:[-*+]|\d+[.)])\s+(?:\[[ x]\]\s+)?(.*)", line)
        if bullet:
            _flush()
            para, para_line = [bullet[1]], base + n
        else:
            if not para:
                para_line = base + n
            para.append(line)
    _flush()
    return out


def _is_command(tok: str) -> bool:
    return tok.split(" ")[0] in _COMMANDS and not _PATHLIKE.match(tok) or bool(re.match(r"\./[\w./-]+(?: |$)", tok))


def _classify(rule: Rule) -> Rule:
    t = rule.text
    never = re.search(rf"\b{_NEVER}\b", t, re.IGNORECASE)
    ticks = [(m.start(), m[1].strip()) for m in re.finditer(r"`([^`]+)`", t)]
    if not never:
        if (m := re.search(r"\b(?:run|use|with|via)\b", t, re.IGNORECASE)) and (cmds := [x for p, x in ticks if p > m.start() and _is_command(x)]):
            rule.kind, rule.value = "use_command", cmds[0]
        return rule
    tail = t[never.end():]
    # Conditions ("don't push unless asked") need judgement, so leave them alone.
    # "Also when" and "even if" widen the rule instead.
    limits = re.sub(r"\b(?:also|even|including|especially) (?:if|when|before|after)\b", "", tail, flags=re.IGNORECASE)
    if re.search(r"\b(?:unless|except|without|if|when|until|before|after)\b", limits, re.IGNORECASE):
        return rule
    after = [x for p, x in ticks if p > never.start()]
    before = [x for p, x in ticks if p < never.start()]
    rule.instead = next((x for x in before if _is_command(x) or _CALL.match(x)), "")
    verb = re.match(r"\s*(?:ever |directly |manually )*(\w+)", tail)
    verb_word = verb[1].lower() if verb else ""
    if re.search(r"\b(?:add|install|introduce)\w*\b.*\b(?:dependenc|package|librar)", tail, re.IGNORECASE):
        rule.kind = "ban_dependency"
    elif verb_word in ("edit", "editing", "change", "changing", "modify", "modifying", "touch", "touching", "write", "delete", "hand"):
        paths = [x for x in after if _PATHLIKE.match(x)]
        if not paths:
            paths = [w for w in re.findall(r"(?<![\w`])((?:[\w.-]+/)+[\w.*-]*)", tail)]
        if paths:
            rule.kind, rule.value = "ban_path", paths[0]
    elif verb_word in ("call", "calling", "use", "using", "run", "running", "invoke", "execute", "import", "with"):
        # The banned word stands right after the verb. A command further on is what to do instead.
        if (m := re.match(rf"\s*(?:ever |directly |manually )*{verb_word}\s+([\w-]+)", tail, re.IGNORECASE)) and m[1] in _COMMANDS:
            rule.kind, rule.value = "ban_command", m[1]
        elif after and (m := _CALL.match(after[0])):
            rule.kind, rule.value = "ban_call", m[1]
        elif after and _is_command(after[0]):
            rule.kind, rule.value = "ban_command", after[0]
    return rule


def command_breaks(rule: Rule, segments: list[str]) -> str | None:
    """The part of a shell command that uses a banned command, if any."""
    want = rule.value.split()
    for seg in segments:
        words = seg.split()
        if len(words) > 2 and words[0].startswith("python") and words[1] == "-m":
            plain = words[2:]
            if want[0].startswith("python"):
                plain = words
        else:
            plain = words
        if plain[: len(want)] == want:
            return seg
    return None


def path_breaks(rule: Rule, path: str) -> bool:
    v = rule.value.removeprefix("./")
    if v.endswith("/") or "." not in v.rsplit("/", 1)[-1] and "*" not in v:
        folder = v.rstrip("/")
        return path.startswith(folder + "/") or f"/{folder}/" in path and not path.startswith("/")
    return path == v or path.endswith("/" + v) or fnmatch(path, v)


def call_breaks(rule: Rule, new_text: str) -> str | None:
    rx = re.compile(rf"(?<![\w.]){re.escape(rule.value)}\s*\(")
    for ln in new_text.splitlines():
        bare = re.sub(r"(['\"]).*?\1", "''", ln).split("#")[0].split("//")[0]
        if (m := rx.search(bare)) and not re.search(r"\b(?:def|function|func|fn)\s+$", bare[: m.start()]):
            return ln.strip()
    return None


def installs_new(segment: str) -> bool:
    return bool(_INSTALLS.match(segment))
