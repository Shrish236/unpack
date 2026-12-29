"""How a steering or skill file is meant to load, and whether it can.

The rules were measured with Kiro CLI 3.13 (December 2026), by giving it one file of every kind and reading its catalogue and log.
Kiro reports none of these problems: a skill it can't use is left out, and steering it can't read loads every time.

`loads` is the shared vocabulary that every agent's converter fills in and the checks compare with the log:
always | on_match (a file pattern) | on_description | on_request (the person names it) | never.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from typing import Any

import yaml

_HEADER = re.compile(r"\A\ufeff?---[ \t]*\r?\n(.*?)\r?\n?^---[ \t]*(?:\r?\n|\Z)", re.DOTALL | re.MULTILINE)
_KEY = re.compile(r"^([A-Za-z0-9_-]+)[ \t]*:[ \t]*(.*?)[ \t]*$")
_SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
MAX_NAME, MAX_DESCRIPTION = 64, 1024
MODES = {"always": "always", "fileMatch": "on_match", "auto": "on_description", "manual": "on_request"}

# What is wrong, in words for people. `{x}` is filled with the detail.
PROBLEMS = {
    "no_header": "it has no header with a name and a description",
    "header_not_first": "something stands before the header's first `---` line, so the header is not read",
    "header_not_closed": "the header has no closing `---` line",
    "header_broken": "the header is not valid YAML{x}",
    "no_name": "the header has no name",
    "bad_name": "the name {x} is not allowed: only small letters, digits and single hyphens, at most 64 characters, and not only a number",
    "no_description": "it has no description, and the description is what decides when it loads",
    "long_description": "its description has {x} characters, and the limit is 1024",
    "wrong_place": "it is nested too deep; the agent looks only for `skills/<name>/SKILL.md`, and no custom agent lists this file",
    "not_mentioned": "it lies inside the skill `{x}`, and that skill doesn't mention it",
    "part_of_skill": "it is a part of the skill `{x}`, which points to it",
    "agent_only": "only the custom agent {x} gets it",
    "wrong_file_name": "the file is called {x} and must be called SKILL.md",
    "same_name": "{x} has the same name and is used instead",
    "no_pattern": "it should load for matching files, but gives no `fileMatchPattern`",
    "unknown_mode": "`inclusion: {x}` is not one of always, fileMatch, auto, manual",
    "no_mode": "it has a description, but no `inclusion: auto`",
}


def split_header(raw: str) -> tuple[str, str, str]:
    """(header text, body, problem code). Without a readable header the body is the whole file."""
    if m := _HEADER.match(raw):
        return m[1], raw[m.end():], ""
    text = raw.lstrip("\ufeff")
    if re.match(r"---[ \t]*(\r?\n|\Z)", text):
        return "", raw, "header_not_closed"
    start = text.lstrip()
    late = _HEADER.match(start) if start != text else None
    return ("", raw, "header_not_first") if late and loose_header(late[1]) else ("", raw, "no_header")


def loose_header(header: str) -> dict[str, str]:
    """What the author meant, read line by line, also where the YAML is broken."""
    out: dict[str, str] = {}
    last = ""
    for line in header.splitlines():
        if m := _KEY.match(line):
            last = m[1]
            out[last] = "" if re.fullmatch(r"[>|][+-]?\d?", m[2]) else m[2].strip("'\"")
        elif last and line.strip() and line[0] in " \t":
            out[last] = f"{out[last]} {line.strip()}".strip()
    return out


def _yaml(header: str) -> dict[str, Any] | None:
    try:
        data = yaml.safe_load(header)
    except (yaml.YAMLError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else {} if data is None else None


def _quoted(header: str) -> str:
    """`description: Rules: use them` with quotes around the value. Kiro does this for skills, not for steering."""
    def _fix(m: re.Match[str]) -> str:
        value = m[2]
        return m[0] if not re.search(r":\s", value) or value[:1] in "'\"[{>|" else f"{m[1]}: {json.dumps(value, ensure_ascii=False)}"
    return "\n".join(_KEY.sub(_fix, line) for line in header.splitlines())


def read_file(raw: str, *, kind: str, path: str) -> dict[str, Any]:
    """The header's facts about one guidance file: name, description, inclusion, patterns, loads, problem."""
    header, body, problem = split_header(raw)
    meta = _yaml(header) if not problem else {}
    detail = ""
    if meta is None and kind == "skill":
        meta = _yaml(_quoted(header))
    if meta is None:
        meta, problem = {}, "header_broken"
        broken = [k for k, v in loose_header(header).items() if re.search(r":\s", v)]
        detail = f": put quotes around the {broken[0]}, because it holds a colon" if broken else ""
    late = _HEADER.match(raw.lstrip("\ufeff").lstrip()) if problem == "header_not_first" else None
    meant = loose_header(late[1] if late else header if header else raw[:4000] if problem == "header_not_closed" else "")
    if problem == "header_broken" and re.search(r"(?m)^\t", header):
        detail = ": a line starts with a tab"
    readable = not problem

    def _word(key: str) -> str:
        value = meta.get(key) if readable else meant.get(key)
        return " ".join(str(value).split()) if value is not None and not isinstance(value, (list, dict)) else ""

    folder = path.split("/")[-2] if "/" in path else ""
    stem = path.rsplit("/", 1)[-1].removesuffix(".md")
    out: dict[str, Any] = {
        "name": _word("name") or (folder if kind == "skill" else stem), "description": _word("description"),
        "inclusion": _word("inclusion"), "patterns": _patterns(meta.get("fileMatchPattern")),
        "header": raw[: len(raw) - len(body)][:4000], "text": body, "first_line": raw[: len(raw) - len(body)].count("\n") + 1,
        "problem": problem, "problem_detail": detail,
    }
    if kind == "skill":
        loads, code, detail = _skill(meta, path, problem, detail)
    elif kind == "steering" and stem != "AGENTS":
        loads, code, detail = _steering(meta, meant, out, problem, detail)
    else:
        loads, code, detail = "always", "", ""
    return out | {"loads": loads, "problem": code, "problem_detail": detail}


def _skill(meta: dict[str, Any], path: str, problem: str, detail: str) -> tuple[str, str, str]:
    """A skill is offered to the agent only when every one of these holds."""
    place = path.split("skills/", 1)[-1].split("/")
    name, about = meta.get("name"), meta.get("description")
    if len(place) != 2:
        return "never", "wrong_place", ""
    if place[-1] != "SKILL.md":
        return "never", "wrong_file_name", place[-1]
    if problem:
        return "never", problem, detail
    if name is None or name == "":
        return "never", "no_name", ""
    if not isinstance(name, str) or len(name) > MAX_NAME or not _SKILL_NAME.fullmatch(name):
        return "never", "bad_name", f"“{str(name)[:80]}”"
    if not isinstance(about, str) or not about.strip():
        return "never", "no_description", ""
    if len(about.strip()) > MAX_DESCRIPTION:
        return "never", "long_description", str(len(about.strip()))
    return "on_description", "", ""


def _steering(meta: dict[str, Any], meant: dict[str, str], out: dict[str, Any], problem: str, detail: str) -> tuple[str, str, str]:
    """Steering that can't be read is loaded every time, whatever its author meant."""
    if problem:
        wanted = MODES.get(meant.get("inclusion", ""), "always")
        return "always", problem if wanted != "always" else "", detail if wanted != "always" else ""
    mode = out["inclusion"]
    if mode not in MODES:
        if mode and mode.lower() != "always":
            return "always", "unknown_mode", mode[:40]
        return "always", "no_mode" if not mode and out["description"] else "", ""
    if mode == "auto" and not out["description"]:
        return "never", "no_description", ""
    if mode == "fileMatch" and not out["patterns"]:
        return "never", "no_pattern", ""
    return MODES[mode], "", ""


def _patterns(value: Any) -> list[str]:
    items = value if isinstance(value, list) else [value]
    return [str(v)[:300] for v in items if isinstance(v, str) and v.strip()][:50]


def mark_same_names(steering: list[dict[str, Any]], skills: list[dict[str, Any]]) -> None:
    """Only one file per name is offered: steering before skills, the workspace before the home folder, `.kiro` before `.agents`, else the last."""
    def _rank(i: int, item: dict[str, Any]) -> tuple[int, int, int, int]:
        return (item["kind"] == "steering", item["scope"] == "workspace", ".agents/" not in item["path"], i)

    best: dict[str, tuple[tuple[int, int, int, int], dict[str, Any]]] = {}
    offered = [i for i in [*steering, *skills] if i["loads"] == "on_description"]
    for n, item in enumerate(offered):
        rank = _rank(n, item)
        if item["name"] not in best or rank > best[item["name"]][0]:
            best[item["name"]] = (rank, item)
    for item in offered:
        if (winner := best[item["name"]][1]) is not item:
            item |= {"loads": "never", "problem": "same_name", "problem_detail": f"`{winner['path']}`"}


NO_PROBLEM = {"part_of_skill", "agent_only"}  # said for information


Agents = dict[str, dict[str, list[str]]]  # name -> {"skills": patterns, "files": patterns}, written like the paths of the guidance
DEFAULT_AGENTS = {"", "unknown", "vibe", "default", "kiro_default", "spec"}  # Kiro's own, which list no files


def agent_file(raw: str, *, is_json: bool) -> tuple[str, dict[str, list[str]]] | None:
    """The name in a custom agent's own file (or nothing), and the files that it lists under `resources`. Kiro treats the two kinds differently:
    `file://` is given to the agent in full when it starts, and the log doesn't say so; of `skill://` it gets the name and the description."""
    try:
        data = json.loads(raw) if is_json else _yaml(split_header(raw)[0])
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    listed = [r.strip() for r in data["resources"] if isinstance(r, str)] if isinstance(data.get("resources"), list) else []
    return str(data.get("name") or "").strip(), {kind: [r.split("://", 1)[1] for r in listed if r.startswith(start) and r != start]
                                                 for kind, start in (("skills", "skill://"), ("files", "file://"))}


def for_agents(snapshot: dict[str, Any], names: list[str]) -> dict[str, Any]:
    """The guidance as the agents of one session had it. What an agent's own file lists reaches that agent, however the file is written.
    Kiro's usual steering and skills still load beside it."""
    agents: Agents = snapshot.get("agents") or {}
    files = [p for n in names for p in agents.get(n, {}).get("files", [])]
    skills = [p for n in names for p in agents.get(n, {}).get("skills", [])]
    out = {k: v for k, v in snapshot.items() if k != "agent_docs"}
    if not files and not skills:
        return out

    def _seen(item: dict[str, Any]) -> dict[str, Any]:
        if covers(files, item["path"]):
            item = {k: v for k, v in item.items() if k != "not_opened"}  # listed, so it comes along wherever the agent is opened
            return item | {"loads": "always", "problem": "", "problem_detail": "", "given_by": ", ".join(n for n in names if n in agents)[:200]}
        if item["kind"] == "skill" and item.get("not_opened") and covers(skills, item["path"]):
            item = {k: v for k, v in item.items() if k != "not_opened"}
        if item["kind"] == "skill" and item["loads"] != "on_description" and covers(skills, item["path"]):
            again = read_file(item["header"] + item["text"], kind="skill", path=".kiro/skills/x/SKILL.md")["problem"]
            if again in ("", "bad_name", "long_description"):
                return item | {"loads": "on_description", "problem": "", "problem_detail": ""}
        return item

    docs = [i for i in map(_seen, [*snapshot.get("repo_docs", []), *snapshot.get("agent_docs", [])])]
    out["steering"] = [*map(_seen, snapshot.get("steering", [])), *(i | {"kind": "steering"} for i in docs if i.get("given_by") and i["kind"] != "skill")]
    out["skills"] = [*map(_seen, snapshot.get("skills", [])), *(i for i in docs if i["kind"] == "skill" and (i.get("given_by") or covers(skills, i["path"])))]
    out["repo_docs"] = [i for i in snapshot.get("repo_docs", []) if not covers(files, i["path"])]
    return out


def mark_reachable(steering: list[dict[str, Any]], skills: list[dict[str, Any]], agents: Agents) -> None:
    """A file that the agent doesn't find by itself may still reach it: through a custom agent that lists it, or through the skill it lies in."""
    for item in [*steering, *skills]:
        by = [name for name, listed in agents.items() if covers(listed["files"], item["path"])]
        if by and item["loads"] == "never":
            item |= {"loads": "on_request", "problem": "agent_only", "problem_detail": ", ".join(f"`{n}`" for n in sorted(by))[:300]}
    texts = {i["path"]: i["text"] for i in skills if i["loads"] == "on_description"}
    for item in skills:
        if item["problem"] not in ("wrong_place", "bad_name", "long_description"):
            continue
        path = item["path"]
        here = read_file(item["header"] + item["text"], kind="skill", path=".kiro/skills/x/SKILL.md")["problem"]
        by = [name for name, listed in agents.items() if covers(listed["skills"], path)]
        if by and here in ("", "bad_name", "long_description"):  # Kiro asks less of a skill that is listed
            item |= {"loads": "on_request", "problem": "agent_only", "problem_detail": ", ".join(f"`{n}`" for n in sorted(by))[:300]}
            continue
        base, _, rest = path.partition("skills/")
        around = f"{base}skills/{rest.split('/')[0]}/SKILL.md"
        if item["problem"] == "wrong_place" and around in texts:
            inner = rest.split("/")[1:-1]
            named = any(re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", texts[around]) for n in (inner[-1], item["name"]))
            item |= {"problem": "part_of_skill" if named else "not_mentioned", "problem_detail": rest.split("/")[0], "loads": "on_request" if named else "never"}


def explain(item: dict[str, Any]) -> str:
    """The problem as half a sentence, or nothing."""
    text = PROBLEMS.get(item.get("problem") or "", "")
    return text.replace("{x}", str(item.get("problem_detail") or ""))


# File patterns

@lru_cache(maxsize=500)
def _regex(pattern: str) -> re.Pattern[str] | None:
    pattern = re.sub(r"(?:\*\*/){2,}", "**/", pattern)
    if pattern.startswith("!") or pattern.count("*") > 12:
        return None
    out, i, depth = "", 0, 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i) and (i == 0 or pattern[i - 1] in "/:"):
            out, i = out + r"(?:.*/)?", i + 3
            continue
        if pattern.startswith("**", i):
            out, i = out + ".*", i + 2
            continue
        if c == "[" and (end := pattern.find("]", i + 2)) > 0:
            inside = pattern[i + 1 : end].replace("\\", "\\\\").replace("[", "\\[")
            out, i = out + "[" + ("^" + inside[1:] if inside[0] in "!^" else inside) + "]", end + 1
            continue
        if c == "{":
            depth += 1
        elif c == "}" and depth:
            depth -= 1
            out, i = out + ")", i + 1
            continue
        out += {"*": "[^/]*", "?": "[^/]", "{": "(?:"}.get(c, "|" if c == "," and depth else re.escape(c))
        i += 1
    try:
        return re.compile(out)
    except re.error:
        return None


def covers(patterns: list[str], path: str) -> bool | None:
    """Whether a file (seen from the workspace folder) matches. None when the patterns can't be judged here."""
    known = [_regex(p) for p in patterns]
    if any(r is not None and r.fullmatch(path) for r in known):
        return True
    return None if None in known or not known else False


def top_folder_only(patterns: list[str], path: str) -> bool:
    """`*.py` covers only files that lie directly in the workspace folder. True if that is why `path` isn't covered."""
    return "/" in path and covers(patterns, path) is False and any(
        "/" not in p and "*" in p and covers([p], path.rsplit("/", 1)[-1]) for p in patterns)


# Changing a header

def set_header(raw: str, key: str, value: str | list[str]) -> str:
    """The file with one header value written safely, and with the header where it is read. Raises ValueError if that is not enough."""
    text = raw.lstrip("\ufeff").lstrip() if split_header(raw)[2] == "header_not_first" else raw
    header, body, problem = split_header(text)
    if problem == "header_not_closed":
        raise ValueError("the header has no end")
    if problem:
        body = text
    line = f"{key}: {json.dumps(value, ensure_ascii=False)}"
    lines, skip, done = [], False, False
    for old in header.splitlines():
        m = _KEY.match(old)
        if m and m[1] == key:
            if not done:
                lines.append(line)
            skip = done = True
        elif not (skip and (not old.strip() or old[0] in " \t-")):
            skip = False
            lines.append(old)
    if not done:
        lines.append(line)
    new = "---\n" + "\n".join(lines) + "\n---\n" + body
    if _yaml("\n".join(lines)) is None:
        raise ValueError("the header has another mistake")
    return new
