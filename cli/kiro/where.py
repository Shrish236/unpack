"""Where the work of a session happened, and where its agent comes from.

People often keep their custom agents, steering and skills in one repository and let them work in others. The folder that was opened then
says little. The work is where files were changed; the agent's home is where its own file is kept, or the files that it lists."""

from __future__ import annotations

import os
import re
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from cli.git_info import get_repo_ref
from cli.kiro.sessions import Project, find_project, get_kiro_home
from cli.kiro.worktrees import Worktrees, main_repo
from unpack_core.guidance import DEFAULT_AGENTS, Agents
from unpack_core.kiro_atif import convert_kiro_session
from unpack_core.shell import with_home
from unpack_core.snapshot import agent_files
from unpack_core.timeline import build_timeline

_PATH = re.compile(r"(?<![\w.:/~-])(?:~|\$HOME|\$\{HOME\})?/[\w.@+-][^\s\"'\\:*?<>|,;()`$\]}]*|(?<![\w./])\.\.(?:/[^\s\"'\\:*?<>|,;()`]+)+")
_GUIDANCE = re.compile(r"(?:^|/)\.(?:kiro|agents)/|(?:^|/)(?:AGENTS|CLAUDE|README)\.md$")
MOST_PATHS = 5000


@dataclass(frozen=True)
class Other:
    """A repository beside the one where the work happened."""

    ref: dict[str, Any]
    root: Path
    roots: tuple[str, ...] = ()  # all the folders it was seen in
    opened: bool = False  # so its steering and skills load
    changed: int = 0  # files
    agent: bool = False  # the custom agent comes from here
    listed: Agents = field(default_factory=dict)  # its files that a custom agent kept elsewhere names, as patterns

    @property
    def name(self) -> str:
        return f"{self.ref['owner']}/{self.ref['name']}"


@dataclass(frozen=True)
class Where:
    project: Project  # where the work happened
    opened: bool = True  # that is also where the agent was opened, so its steering and skills load
    others: tuple[Other, ...] = ()
    agent_repo: str = ""  # the custom agent's home, if it is known
    agent_unsure: bool = False  # it was found through the session that started this one, so what of it reached the agent isn't known
    same: tuple[str, ...] = ()  # further folders of the project's repository, such as worktrees
    root: Path | None = None  # set if paths are to be told from here, and not from the folder that was opened

    @property
    def name(self) -> str:
        return f"{self.project.ref['owner']}/{self.project.ref['name']}"

    def without(self, names: set[str]) -> Where:
        """As if nothing was known of these repositories."""
        return replace(self, others=tuple(o for o in self.others if o.name not in names), agent_repo="" if self.agent_repo in names else self.agent_repo)

    def places(self) -> dict[str, Any] | None:
        """For the session's own text, see timeline.py. None if the folder that was opened says it all."""
        if not self.others and not self.same and self.root is None:
            return None
        repos = [{"root": r, "name": o.name} for o in self.others for r in o.roots or (str(o.root),)]
        repos += [{"root": r, "name": ""} for r in self.same]
        agent = self.agent_repo if self.agent_repo != self.name else ""
        return {k: v for k, v in (("root", str(self.root) if self.root else ""), ("home", str(Path.home())), ("agent_repo", agent), ("repos", repos)) if v}


class _Repos:
    """Finds the repository of a path without starting git for each one."""

    def __init__(self, worktrees: Worktrees | None) -> None:
        self.trees = worktrees
        self.kept: dict[Path, Path | None] = {}
        self.keys: dict[Path, str] = {}
        self.refs: dict[str, tuple[dict[str, Any], Path]] = {}  # key -> repository, the folder it was first seen in
        self.roots: dict[str, set[str]] = defaultdict(set)

    def tree(self, path: Path) -> Path | None:
        """The folder with the `.git` that a path lies in. The home folder is nobody's project, even if it is kept in git."""
        if path not in self.kept:
            up = path.parent
            try:
                here = path != up and path != Path.home() and (path / ".git").exists()
            except OSError:
                here = False
            self.kept[path] = path if here else self.tree(up) if path != up else None
        return self.kept[path]

    def key(self, tree: Path) -> str:
        if tree not in self.keys:
            real = Path(os.path.realpath(tree))
            ref = get_repo_ref(main_repo(real) or real)
            key = f"{ref['owner']}/{ref['name']}".lower()
            self.keys[tree] = key
            self.refs.setdefault(key, (ref, real))
            self.roots[key] |= {str(tree), str(real)}
        return self.keys[tree]

    def of(self, path: Path, deleted: bool = False) -> str:
        """The repository's key, or nothing. `deleted`: also look for a worktree that is gone."""
        if tree := self.tree(path):
            return self.key(tree)
        if deleted and self.trees is not None and not path.parent.is_dir() and (hit := self.trees.tree_of(path)):
            key = self.key(hit[1])
            self.roots[key].add(str(hit[0]))
            return key
        return ""


def _named(text: str, cwd: str) -> set[Path]:
    """The folders of all paths in a log."""
    home, found = str(Path.home()), set()
    for hit in dict.fromkeys(_PATH.findall(text)):
        found.add(Path(os.path.normpath(os.path.join(cwd or "/", with_home(hit, home)))).parent)
        if len(found) >= MOST_PATHS:
            break
    return found


def _score(meta: dict[str, Any], lines: list[str], subs: dict[str, list[str]], key_of: Callable[[str, bool], str]) -> tuple[dict[str, set[str]], Counter[str]]:
    """Per repository: the files that were changed, and how much was run or looked at in it."""
    tl = build_timeline(convert_kiro_session(session_meta=meta, lines=lines, sub_executions=subs), home=str(Path.home()))
    changed: dict[str, set[str]] = defaultdict(set)
    used: Counter[str] = Counter()
    for path in [c.path for e in tl.events if e.turn not in tl.copied_turns for c in e.changes] + [p for s in tl.subagents for p in s["edits"]]:
        if key := key_of(path, True):
            changed[key].add(path)
    for e in tl.events:
        if e.denied or e.turn in tl.copied_turns or e.kind not in ("shell", "read", "search"):
            continue
        # What the agent reads of its own rules is no work. A command counts where it ran, a look at a file where the file is.
        looked = [p for p in (e.reads or [e.path]) if p and not _GUIDANCE.search(p)]
        ran = e.shell.ran_in[-1:] if e.shell else []
        if ran and not (ran == ["."] and looked):
            looked = [ran[0] + "/x"]
        used.update({k for p in looked if (k := key_of(p, False))})
    return changed, used


def _most(changed: dict[str, set[str]], used: Counter[str], base: str) -> str:
    if changed:
        return max(changed, key=lambda k: (len(changed[k]), k == base, used[k]))
    if used:
        key, n = used.most_common(1)[0]
        if key != base and n >= 2 and 3 * n >= 2 * used.total():
            return key
    return base


def _agent_home(names: list[str], cwd: str, opened: dict[str, Path], starter: Callable[[], list[str]], repos: _Repos,
                kiro_dir: Path | None) -> tuple[str, bool, dict[str, Agents]]:
    """(home, found only through the starter, files of other repositories that the agents list)."""
    home, unsure, listed = "", False, defaultdict(dict)
    personal = agent_files(Path.home() / ".kiro") | (agent_files(kiro_dir) if kiro_dir else {})
    for name in names:
        if hit := next((k for k, root in opened.items() if name in agent_files(root / ".kiro")), ""):
            home = home or hit  # used before a personal one of the same name
        elif name in personal:
            file, agent = personal[name]
            seen: Counter[str] = Counter()
            for uri in agent["prompt"]:
                if uri.startswith(("/", "~")) and (key := repos.of(Path(with_home(uri, str(Path.home()))))):
                    seen[key] += 1
            for kind in ("files", "skills"):
                for p in agent[kind]:
                    full = with_home(p, str(Path.home()))
                    if ".." in p.split("/") and not full.startswith("/"):  # a personal agent's paths start from the folder that was opened
                        full = os.path.normpath(os.path.join(cwd, full))
                    if full.startswith("/") and (tree := repos.tree(Path(full.split("*", 1)[0]))):
                        key = repos.key(tree)
                        seen[key] += 1
                        listed[key].setdefault(name, {"files": [], "skills": []})[kind].append(os.path.relpath(full, tree))
            kept_in = repos.of(Path(os.path.realpath(file)))  # it may be a link into a repository
            home = home or kept_in or (seen.most_common(1)[0][0] if seen else "")
        elif not home:
            for p in starter():
                tree = repos.tree(Path(p).expanduser())
                if tree and (found := agent_files(tree / ".kiro").get(name)):
                    home, unsure = repos.key(tree), True
                    listed[home][name] = {k: found[1][k] for k in ("files", "skills")}
                    break
    return home, unsure, dict(listed)


def locate(places: list[str], meta: dict[str, Any], lines: list[str], subs: dict[str, list[str]], worktrees: Worktrees | None = None,
           starter: Callable[[], list[str]] = list, agents_seen: list[str] | None = None, kiro_dir: Path | None = None) -> Where:
    text = "\n".join(lines)
    project = find_project(places, lambda: text, worktrees, starter)
    repos = _Repos(worktrees)
    folders = [Path(p).expanduser() for p in places if p]
    cwd = folders[0] if folders else None
    opened = {repos.key(t): t for f in reversed(folders) if f.exists() and (t := repos.tree(f))}
    base = repos.key(project.root) if project.root and project.kind != "folder" else "."
    gone = [f for f in folders if not f.exists() or project.kind == "folder"]  # what lies in there is the project's, wherever that is now

    def _key(path: str, deleted: bool) -> str:
        full = Path(os.path.normpath(os.path.join(str(cwd or "/"), path)))
        if any(f == full or f in full.parents for f in gone) and not (repos.tree(full) and project.kind == "folder"):
            return base
        return repos.of(full, deleted) if not _in(full, get_kiro_home(kiro_dir)) else ""

    changed: dict[str, set[str]] = {}
    work = base
    if len(opened) > 1 or project.kind != "repo" or any((t := repos.tree(d)) and repos.key(t) != base or not os.path.exists(d) for d in _named(text, str(cwd or ""))):
        changed, used = _score(meta, lines, subs, _key)
        work = _most(changed, used, base)
    names = list(dict.fromkeys(n for n in [*(agents_seen or []), str(meta.get("agentMode") or "")] if n not in DEFAULT_AGENTS))
    home, unsure, listed = _agent_home(names, str(cwd or "/"), opened, starter, repos, kiro_dir) if names else ("", False, {})

    if work != base:
        ref, root = repos.refs[work]
        tree = Path(os.path.realpath(opened.get(work) or root))
        here = main_repo(tree)
        project = Project(ref, tree, "repo" if work in opened else "elsewhere", tree.name if here else "")
    others = []
    for key in dict.fromkeys([*changed, *opened, *listed, *filter(None, [home])]):
        if key not in (work, ".") and key in repos.refs:
            ref, root = repos.refs[key]
            others.append(Other(ref, root, tuple(sorted(repos.roots[key])), key in opened, len(changed.get(key, ())), key == home, listed.get(key, {})))
    others.sort(key=lambda o: (not o.agent, -o.changed, o.name))
    is_open = work in opened or project.kind == "folder"
    outside = bool(project.root and cwd and cwd.is_dir() and project.kind != "folder" and not _in(Path(os.path.realpath(cwd)), project.root))
    root = project.root if outside else None
    inner = {str(cwd), os.path.realpath(cwd)} if cwd else set()
    # The folder that was opened stands for the project, unless that lies elsewhere. Worktrees and other names of it are the same place.
    seen_in = {r for r in repos.roots.get(work, set()) if r != str(root)} if work in changed or outside else set()
    same = tuple(sorted(r for r in seen_in if outside or r not in inner and not any(_in(Path(i), Path(r)) for i in inner)))
    name_of = f"{repos.refs[home][0]['owner']}/{repos.refs[home][0]['name']}" if home in repos.refs else ""
    return Where(project, is_open, tuple(others), name_of, unsure, same, root)


def _in(path: Path, folder: Path) -> bool:
    return path == folder or folder in path.parents
