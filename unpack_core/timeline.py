"""A flat, ordered view of one ATIF session, which is all the checks look at.

Nothing here knows which agent wrote the session. Shell commands are already read (see shell.py), so
`cat > file` appears as an edit and `cat file` as a read.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from typing import Any

from .schema import EXT, UNKNOWN
from .shell import ShellFacts, read_shell, relative, with_home

_OLD_KEYS = ("oldStr", "old_string", "old_str", "oldText", "old_text", "old_content")
_NEW_KEYS = ("newStr", "new_string", "new_str", "newText", "new_text", "new_content")
_BODY_KEYS = ("text", "content", "file_text", "fileText", "contents", "body")
REPORT = "send_message"  # how a step of a workflow tells the session that started it about its result
CODE_FILE = re.compile(
    r"\.(?:py|js|jsx|ts|tsx|mjs|cjs|go|rs|java|kt|kts|rb|php|c|cc|cpp|h|hpp|cs|swift|scala|sh|sql|vue|svelte|ex|exs|lua|r|dart)$",
    re.IGNORECASE,
)


@dataclass
class Change:
    """One file changed by one action."""

    path: str
    old: str | None  # the text replaced; None when the log doesn't say
    new: str | None
    whole_file: bool = False
    deleted: bool = False


_TRY_TOOL = re.compile(r"(?i)browser|playwright|puppeteer|devtools|postman|http_?request|api_?(?:test|call|request)")


@dataclass
class Event:
    step: int
    turn: int
    kind: str  # user | say | thinking | read | edit | shell | search | skill | tool | note
    text: str = ""
    name: str = ""
    command: str = ""
    output: str = ""
    failed: bool = False
    denied: bool = False
    denied_by: str = ""  # user | policy
    path: str = ""  # the file the action was aimed at, even when it was denied or failed
    finished: bool = True
    reads: list[str] = field(default_factory=list)
    read_part: dict[str, str] = field(default_factory=dict)
    changes: list[Change] = field(default_factory=list)
    shell: ShellFacts | None = None
    args: dict[str, Any] = field(default_factory=dict)
    loaded_path: str = ""  # the guidance file this action gave to the agent, where the log names it
    note: str = ""  # for kind == "note": compaction, rollback, guidance_loaded, error_shown, ...
    ext: dict[str, Any] = field(default_factory=dict)
    credits_so_far: float | None = None
    time: str = ""
    by_program: bool = False  # kind "user", but written by a workflow, another agent or a script

    @property
    def is_test(self) -> bool:
        return bool(self.shell and self.shell.ran_tests and not self.denied)

    @property
    def tries_out(self) -> bool:
        """It used the running program: a request to a server, or a browser or API tool. Less than a test run, but not nothing."""
        if not self.finished or self.denied:
            return False
        return bool(self.shell and self.shell.sent_requests) or (self.kind == "tool" and not self.failed and bool(_TRY_TOOL.search(self.name)))

    @property
    def edits_code(self) -> bool:
        return any(CODE_FILE.search(c.path) for c in self.changes)


@dataclass
class Timeline:
    session_id: str
    events: list[Event]
    turns: list[dict[str, Any]]
    root: str = ""  # of the repository where the work happened. Paths in it are relative
    cwd: str = ""  # the folder that was opened
    repos: list[dict[str, Any]] = field(default_factory=list)  # other repositories the session had to do with: {root, name}. Their paths read "name:path"
    agent_repo: str = ""  # the one that the custom agent's own file is kept in, if it isn't the one above
    agent: str = ""
    model: str = ""
    complete: bool = False
    capture_mode: str = "full"
    guidance: Any = UNKNOWN  # list of {path, kind, content_hash, ...} or "unknown"
    subagents: list[dict[str, Any]] = field(default_factory=list)
    subagent_events: dict[str, list[Event]] = field(default_factory=dict)  # what each of them did, by its id
    credits: dict[str, float] = field(default_factory=dict)
    agents: list[str] = field(default_factory=list)  # who ran it: Kiro's own agent or custom ones
    agents_known: bool = True  # False: a custom agent whose file isn't known, so nobody can say what it was given
    run: dict[str, Any] = field(default_factory=dict)  # see kiro_atif._run; empty for a plain session of a person

    @property
    def automatic(self) -> bool:
        """Started by a workflow, another agent or a script."""
        return self.run.get("kind", "person") != "person"

    def person_acts(self) -> list[str]:
        """What only a person can have done here: a program that starts sessions does none of it."""
        own = [e for e in self.events if e.turn not in self.copied_turns]
        return [what for what, seen in (
            ("said something while the agent worked", any(e.kind == "user" and e.note == "mid_turn_message" for e in own)),
            ("refused an action", any(e.denied and e.denied_by == "user" for e in own)),
            ("went back to an earlier point", any(e.note == "rollback" or e.ext.get("after_rewind") for e in own)),
        ) if seen]

    @property
    def copied_turns(self) -> set[int]:
        return {t["turn"] for t in self.turns if t.get("copied")}

    def relative(self, path: str) -> str:
        return name_path(relative(path, "", self.root), self.repos) if path.startswith("/") else path

    def seen_by(self, item: dict[str, Any], *, own_only: bool = False) -> list[Event]:
        """The events that a guidance file has a say in. A repository's file speaks of what happens in that repository. What a custom agent
        brings along goes with it wherever it works (`everywhere`), unless `own_only`."""
        if not self.repos:
            return self.events
        own, anywhere = str(item.get("repo") or ""), item.get("scope") == "global" or (bool(item.get("everywhere")) and not own_only)
        return [self._as_seen(e, own, anywhere) for e in self.events]

    def _as_seen(self, e: Event, own: str, anywhere: bool) -> Event:
        def _from(path: str) -> str | None:
            repo, rest = split_name(path, self.repos)
            return rest if anywhere or repo == own else None

        out = replace(e, reads=[p for x in e.reads if (p := _from(x)) is not None],
                      changes=[replace(c, path=p) for c in e.changes if (p := _from(c.path)) is not None])
        if e.shell and not anywhere:
            here = [split_name(f, self.repos)[0] == own for f in e.shell.ran_in]
            out.shell = replace(e.shell, segments=[s for s, ok in zip(e.shell.segments, here, strict=True) if ok],
                                installs=e.shell.installs if any(here) else [])
        return out

    def users(self) -> list[Event]:
        return [e for e in self.events if e.kind == "user"]

    def final_answer(self, turn: int | None = None) -> Event | None:
        says = [e for e in self.events if e.kind == "say" and (turn is None or e.turn == turn)]
        if not says:
            return None
        # Only the last thing said counts as the answer, and only when no action follows it.
        after = [e for e in self.events if e.step > says[-1].step and e.turn == says[-1].turn
                 and e.kind in ("edit", "shell", "read", "tool") and e.name != REPORT]
        return None if after else says[-1]

    def loaded_guidance(self, before: int | None = None) -> dict[str, int]:
        """path -> first step at which the log shows the file being given to, or read by, the agent."""
        out: dict[str, int] = {}
        if len(self.agents) == 1 and isinstance(self.guidance, list):  # after a switch it isn't known from when on
            out = {g["path"]: 0 for g in self.guidance if g.get("given_by")}
        for e in self.events:
            if before is not None and e.step >= before:
                break
            if e.note == "guidance_loaded":
                # The start-of-session record can be written late, but describes the start.
                at = 0 if e.ext.get("mode") == "session_start" else e.step
                for p in e.ext.get("paths", []):
                    out.setdefault(self.relative(p), at)
            if e.loaded_path:
                out.setdefault(e.loaded_path, e.step)
            for p in e.reads:
                if not e.failed:
                    out.setdefault(p, e.step)
        if before is not None:
            for e in self.events:
                if e.note == "guidance_loaded" and e.ext.get("mode") == "session_start":
                    for p in e.ext.get("paths", []):
                        out.setdefault(self.relative(p), 0)
        return out

    def credits_at(self, step: int, *, after: bool = False) -> float | None:
        """The running credit total when `step` was reached."""
        best: float | None = None
        for e in self.events:
            if e.credits_so_far is None:
                continue
            if e.step < step or (e.step == step):
                best = e.credits_so_far
            elif after:
                return e.credits_so_far
            else:
                break
        return best

    def total_credits(self) -> float | None:
        if self.credits:
            return round(sum(self.credits.values()), 6)
        known = [t["credits"] for t in self.turns if t.get("credits") is not None and not t.get("copied")]
        return round(sum(known), 6) if known else None

    @property
    def models(self) -> list[str]:
        """The models that worked in this session, in the order of their first turn."""
        return list(dict.fromkeys(t["model"] for t in self.turns if t.get("model") and not t.get("copied"))) or ([self.model] if self.model else [])

    @property
    def subagents_changed_unknown(self) -> bool:
        """Work done by a subagent that the log doesn't let us see."""
        return any(not s["log_found"] or s["edits"] for s in self.subagents)


def name_path(path: str, repos: list[dict[str, Any]]) -> str:
    """A path outside the main repository, told by the repository it lies in. `repos` holds {root, name}; no name means the main one."""
    for r in sorted(repos, key=lambda r: -len(r["root"])):  # one may lie inside another
        if path == r["root"] or path.startswith(r["root"] + "/"):
            rest = path[len(r["root"]) + 1:] or "."
            return f"{r['name']}:{rest}" if r["name"] else rest
    return path


def _inside(repos: list[dict[str, Any]], root: str) -> list[dict[str, Any]]:
    """Those that lie inside the main repository, as they are told from there."""
    return [r | {"root": short} for r in repos if r["name"] and root and not (short := relative(r["root"], "", root)).startswith("/") and short != "."]


def split_name(path: str, repos: list[dict[str, Any]]) -> tuple[str, str]:
    """(repository, path in it). The repository is empty for the main one, and for a path outside all of them."""
    for r in repos:
        if r["name"] and path.startswith(r["name"] + ":"):
            return r["name"], path[len(r["name"]) + 1:]
    return "", path


def _pick(args: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for k in keys:
        if isinstance(args.get(k), str):
            return args[k]
    return None


def _changes(kind: str, body: dict[str, Any], args: dict[str, Any], cwd: str, root: str) -> list[Change]:
    if kind == "file_write":
        path = relative(body.get("path", ""), cwd, root)
        nested = args.get("edits")
        if isinstance(nested, list) and nested:
            return [
                Change(path, _pick(e, _OLD_KEYS), _pick(e, _NEW_KEYS)) for e in nested if isinstance(e, dict)
            ]
        old, new = _pick(args, _OLD_KEYS), _pick(args, _NEW_KEYS)
        if new is not None or old is not None:
            return [Change(path, old, new)]
        text = _pick(args, _BODY_KEYS)
        if body.get("operation") == "append":
            return [Change(path, "", text)]
        return [Change(path, None, text, whole_file=text is not None)]
    if kind == "file_delete":
        return [Change(relative(body.get("path", ""), cwd, root), None, None, deleted=True)]
    if kind == "file_move":
        return [
            Change(relative(body.get("source", ""), cwd, root), None, None, deleted=True),
            Change(relative(body.get("destination", ""), cwd, root), None, None),
        ]
    return []


def _text(parts: list[dict[str, Any]] | None) -> str:
    return "\n".join(p.get("text") or "" for p in parts or [] if p.get("type") == "text").strip()


def _action_event(step: dict[str, Any], a: dict[str, Any], turn: int, root: str, opened: str, home: str) -> Event:
    ext = (a.get("extensions") or {}).get(EXT, {})
    canon = a.get("canonical") or {}
    kind = canon.get("type") or ""
    body = canon.get(kind) or {}
    args = a.get("arguments") or {}
    e = Event(
        step=int(step["step_id"]), turn=turn, kind="tool", name=a.get("name", ""),
        output=_text(a.get("output")), failed=bool(a.get("errored")),
        denied=(a.get("approval") or {}).get("decision") == "rejected",
        denied_by=(a.get("approval") or {}).get("authority", ""),
        finished=bool(ext.get("finished", True)), args=args, ext=ext, time=step.get("start_time", ""),
    )
    if ext.get("loaded_path") and not e.failed and not e.denied:
        e.loaded_path = relative(ext["loaded_path"], "", root) if ext["loaded_path"].startswith("/") else ext["loaded_path"]
    if body.get("path"):
        e.path = relative(body["path"], opened, root)
    cwd = relative(body.get("cwd") or opened, opened, "") if kind == "shell_command" else opened
    if kind == "shell_command":
        e.kind = "shell"
        e.command = body.get("command", "")
        e.shell = read_shell(with_home(e.command, home), e.output, body.get("exit_code"), cwd=cwd, root=root)
        e.reads = e.shell.reads
        e.read_part = dict(e.shell.read_parts)
        if not e.failed and not e.denied and e.finished:
            e.changes = [Change(p, None, e.shell.written_text.get(p), whole_file=p in e.shell.written_text)
                         for p in e.shell.writes]
            e.changes += [Change(p, None, None, deleted=True) for p in e.shell.deletes]
            for src, dst in e.shell.moves:
                e.changes += [Change(src, None, None, deleted=True), Change(dst, None, None)]
    elif kind == "file_read":
        e.kind = "read"
        path = relative(body.get("path", ""), opened, root)
        e.reads = [path]
        start, end = body.get("line_start"), body.get("line_end")
        e.read_part = {path: "" if start is None and end is None else f"{start}-{end}"}
    elif kind in ("file_write", "file_delete", "file_move"):
        e.kind = "edit"
        if not e.failed and not e.denied and e.finished:
            e.changes = _changes(kind, body, args, opened, root)
    elif kind in ("file_search", "file_list", "search", "web_fetch"):
        e.kind = "search"
    elif kind == "skill_activate":
        e.kind = "skill"
        e.name = body.get("skill_name", "")
    if e.name == REPORT:
        e.text = str(args.get("message") or "")
    return e


def _name_event(e: Event, repos: list[dict[str, Any]]) -> None:
    def _n(path: str) -> str:
        return name_path(path, repos)

    e.path, e.loaded_path, e.reads = _n(e.path), _n(e.loaded_path), [_n(p) for p in e.reads]
    e.read_part = {_n(p): v for p, v in e.read_part.items()}
    for c in e.changes:
        c.path = _n(c.path)
    if s := e.shell:
        s.reads, s.writes, s.deletes, s.ran_in = ([_n(p) for p in x] for x in (s.reads, s.writes, s.deletes, s.ran_in))
        s.moves = [(_n(a), _n(b)) for a, b in s.moves]
        s.read_parts, s.written_text = {_n(p): v for p, v in s.read_parts.items()}, {_n(p): v for p, v in s.written_text.items()}


def build_timeline(atif_text: str, home: str = "") -> Timeline:
    """Flatten an ATIF document (NDJSON text). The first trajectory is the session itself. `home`: the person's home folder, if known."""
    heads: dict[str, dict[str, Any]] = {}
    steps: dict[str, list[dict[str, Any]]] = {}
    for line in atif_text.split("\n"):
        if not line.strip():
            continue
        rec = json.loads(line)
        if rec["type"] == "trajectory":
            heads[rec["trajectory_id"]] = rec["trajectory"]
            steps.setdefault(rec["trajectory_id"], [])
        elif rec["type"] == "step":
            steps.setdefault(rec["trajectory_id"], []).append(rec["step"])
    if not heads:
        raise ValueError("the document holds no session")
    main_id = next(iter(heads))
    head = heads[main_id]
    ext = (head.get("extensions") or {}).get(EXT, {})
    envs = head.get("environments") or [{}]
    opened = envs[0].get("cwd") or ""
    places = ext["places"] if isinstance(ext.get("places"), dict) else {}
    root, home = str(places.get("root") or opened), str(places.get("home") or home)
    repos = sorted(({"root": str(r["root"]), "name": str(r.get("name") or "")} for r in places.get("repos") or [] if r.get("root")), key=lambda r: -len(r["root"]))
    repos += _inside(repos, root)
    tl = Timeline(
        session_id=main_id, events=[], turns=ext.get("turns") or [], root=root, cwd=opened, repos=repos, agent_repo=str(places.get("agent_repo") or ""),
        agent=head.get("agent", {}).get("name", ""),
        model=(head.get("agent", {}).get("model") or {}).get("name", ""),
        complete=head.get("status") == "completed",
        capture_mode=ext.get("capture_mode", "full"),
        guidance=ext.get("guidance_available", UNKNOWN),
        credits=ext["credits"] if isinstance(ext.get("credits"), dict) else {},
        agents=[str(n) for n in ext.get("agents") or []], agents_known=ext.get("agents_known") is not False,
        run=ext["run"] if isinstance(ext.get("run"), dict) else {},
    )
    for s in steps[main_id]:
        tl.events += _step_events(s, root, opened, home)
    for e in tl.events if repos else []:
        _name_event(e, repos)
    for e in tl.events:  # a person can still step in while such a session works
        e.by_program = e.kind == "user" and tl.automatic and e.note != "mid_turn_message"
    for tid, sub in heads.items():
        if tid == main_id:
            continue
        sub_events = [e for s in steps[tid] for e in _step_events(s, root, opened, home)]
        for e in sub_events:
            _name_event(e, repos)
        its = (sub.get("extensions") or {}).get(EXT, {})
        tl.subagent_events[tid] = sub_events
        tl.subagents.append({
            "id": tid, "name": sub.get("agent", {}).get("name", ""),
            "log_found": bool((sub.get("extensions") or {}).get(EXT, {}).get("log_found", True)),
            "edits": [c.path for e in sub_events for c in e.changes],
            "ran_tests": any(e.is_test for e in sub_events),
            **{k: its[k] for k in ("task", "result", "went_well", "own_session") if k in its},
        })
    return tl


def _step_events(s: dict[str, Any], root: str, opened: str, home: str) -> list[Event]:
    ext = (s.get("extensions") or {}).get(EXT, {})
    turn = int(ext.get("turn") or 0)
    base: dict[str, Any] = {
        "step": int(s["step_id"]), "turn": turn, "time": s.get("start_time", ""), "ext": ext,
    }
    out: list[Event] = []
    text = _text(s.get("content"))
    if s["source"] == "user":
        out.append(Event(kind="user", text=text, note=str(ext.get("kind") or ""), **base))
    elif s["source"] == "system":
        note = "compaction" if s.get("compaction") else str(ext.get("kind") or "")
        if s.get("error"):
            text = f"{s['error'].get('code') or ''}: {s['error'].get('message') or ''}"
        out.append(Event(kind="note", text=text, note=note, **base))
    else:
        for p in s.get("content") or []:
            if p.get("type") == "reasoning":
                out.append(Event(kind="thinking", text=(p.get("reasoning") or {}).get("text") or "", **base))
        if text:
            out.append(Event(kind="say", text=text, **base))
        out += [_action_event(s, a, turn, root, opened, home) for a in s.get("actions") or []]
    if out and ext.get("credits_so_far") is not None:
        out[-1].credits_so_far = float(ext["credits_so_far"])
    return out
