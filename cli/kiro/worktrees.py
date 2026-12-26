"""Finds the repository that a git worktree belongs to, also when the worktree is already deleted.

Workflows give each agent a worktree of its own and often delete it afterwards. The session then names a folder that is gone."""

from __future__ import annotations

import json
import os
import re
import shlex
import threading
import time
from collections import Counter
from pathlib import Path

from cli.git_info import GitError, parse_remote_url, run_git

KEEP_SECONDS = 600
_IN_GIT = re.compile(r"(/[^\s\"'\\:]+?)/\.git/worktrees/")
_ORIGIN = re.compile(r"(?:origin(?:\\t|\s)+|\bTo )((?:https?://|ssh://|git@)[^\s\"'\\]+)(?: \((?:fetch|push)\)|\\n|\n)")
_ADD = re.compile(rb"worktree add ([^\n]{1,600})")
_TAKES_VALUE = ("-b", "-B", "--reason", "--orphan")


def main_repo(place: Path) -> Path | None:
    """The repository's own folder if `place` is an extra worktree of it, else none."""
    try:
        own, shared = run_git(["rev-parse", "--absolute-git-dir", "--git-common-dir"], cwd=place).strip().split("\n")
    except (GitError, OSError, ValueError):
        return None
    common = Path(os.path.realpath(place / shared))
    if Path(os.path.realpath(own)) == common:
        return None
    if common.name != ".git" and common.parent.name in ("modules", "worktrees"):  # a submodule keeps its data elsewhere
        return None
    return common.parent if common.name == ".git" else common


def looks_like_worktree(path: Path) -> bool:
    return any(re.search(r"(?i)(^|[-_.])worktrees?$", p) for p in path.parts)


def _added(command: str, cwd: str) -> tuple[Path, Path] | None:
    """(new worktree, folder the command ran in) of what follows "git worktree add"."""
    command = re.split(r"&&|\|\||[;|]|\\n|(?<!\\)\"", command)[0].replace('\\"', '"')
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    skip = False
    for w in words:
        if skip or w.startswith("-"):
            skip = not skip and w in _TAKES_VALUE
            continue
        if "$" in w or "`" in w:
            return None
        return Path(os.path.normpath(Path(cwd) / Path(w).expanduser())), Path(cwd)
    return None


class Worktrees:
    """What this machine's sessions and repositories tell about worktrees. Read only when a folder is gone, then kept a while."""

    def __init__(self, kiro_dir: Path | None = None) -> None:
        self.kiro_dir = kiro_dir
        self._lock = threading.RLock()  # several sessions are checked at the same time
        self._read_at = 0.0
        self._repos: dict[Path, set[str] | None] = {}  # its files, once asked for
        self._made: dict[Path, Path] = {}  # worktree -> repository

    def _read(self) -> None:
        if self._read_at and time.monotonic() - self._read_at < KEEP_SECONDS:
            return
        from cli.kiro.sessions import _git_root, session_logs

        self._read_at, self._repos, self._made = time.monotonic(), {}, {}
        root_of: dict[str, Path | None] = {}

        def _main(place: str) -> Path | None:
            if place not in root_of:
                p = Path(place).expanduser()
                root = _git_root(p) if p.is_dir() else None
                root_of[place] = (main_repo(root) or root) if root else None
            return root_of[place]

        added = []
        for folder, _, _ in session_logs(self.kiro_dir):
            try:
                places = [str(p) for p in json.loads((folder / "session.json").read_text(encoding="utf-8", errors="replace")).get("workspacePaths") or [] if p]
                log = (folder / "messages.jsonl").read_bytes()
            except (OSError, ValueError, AttributeError):
                continue
            for p in places:
                if root := _main(p):
                    self._repos.setdefault(root, None)
            for m in _ADD.finditer(log):
                before = log[max(0, m.start() - 400): m.start()].decode("utf-8", errors="replace")
                into = re.search(r"git -C (\S+) $", before) or re.search(r"(?:^|[\"\s;&])cd ([^\s\"\\;&]+) ?(?:&&|;)[^\"]*$", before)
                where = into[1].strip("'") if into else ""
                if not where.startswith("/"):
                    where = os.path.join(places[0], where) if places else ""
                if where and (hit := _added(m[1].decode("utf-8", errors="replace"), where)):
                    added.append(hit)
        for tree, ran_in in added:
            if (root := _main(str(ran_in))) and tree != root:
                self._made[tree] = root
                self._repos.setdefault(root, None)
        for root in self._repos:  # git remembers a deleted worktree until it is pruned
            for note in (root / ".git/worktrees").glob("*/gitdir"):
                try:
                    self._made[Path(note.read_text().strip()).parent] = root
                except (OSError, UnicodeDecodeError):
                    continue

    def _files(self, root: Path) -> set[str]:
        files = self._repos.get(root)
        if files is None:
            files = self._repos[root] = set(run_git(["ls-files"], cwd=root, check=False).split("\n")) - {""}
        return files

    def made_from(self, folder: Path) -> Path | None:
        """The repository, by git's own notes or the command that made the worktree."""
        with self._lock:
            self._read()
            return next((self._made[p] for p in (folder, *folder.parents) if p in self._made), None)

    def tree_of(self, path: Path) -> tuple[Path, Path] | None:
        """(worktree, its repository) of a path in a worktree that this machine knew."""
        with self._lock:
            self._read()
            return next(((p, self._made[p]) for p in path.parents if p in self._made), None)

    def find(self, folder: Path, text: str, starter: list[str]) -> Path | None:
        """The repository of a deleted folder. `starter`: the folders of the session that started this one."""
        named = Counter(m for m in _IN_GIT.findall(text) if (Path(m) / ".git").is_dir())
        if named:
            return Path(named.most_common(1)[0][0])
        if root := self.made_from(folder):
            return root
        from cli.kiro.sessions import _git_root

        for p in starter:
            place = Path(p).expanduser()
            if place.is_dir() and (root := _git_root(place)) and root != Path.home():
                return main_repo(root) or root
        return self.named_in(text) or self._by_files(folder, text)

    def named_in(self, text: str) -> Path | None:
        """The one known repository whose folder the session names again and again."""
        with self._lock:
            self._read()
            repos = list(self._repos)
        seen = Counter({r: n for r in repos if (n := len(re.findall(re.escape(str(r)) + r"(?![\w.-])", text))) >= 3}).most_common(2)
        return seen[0][0] if seen and (len(seen) == 1 or seen[0][1] >= 2 * seen[1][1]) else None

    def _by_files(self, folder: Path, text: str) -> Path | None:
        """The one known repository that holds the files the session touched. None when that isn't clear."""
        touched = {m.rstrip(".") for m in re.findall(re.escape(str(folder)) + r"/([^\s\"'\\:*?<>|,;)]+)", text)}
        with self._lock:
            files = {r: self._files(r) & touched for r in self._repos}
        score = {}
        for root, hit in files.items():
            own = {f for f in hit if sum(f in other for other in files.values()) == 1}  # a README is in every repository
            named = any(p == root.name or re.match(re.escape(root.name) + r"[-_.]", p) for p in folder.parts[-3:])
            if (named and own) or (len(own) >= 3 and len(hit) >= 0.6 * len({f for h in files.values() for f in h})):
                score[root] = len(own)
        best = sorted(score, key=lambda r: -score[r])
        return best[0] if best and (len(best) == 1 or score[best[0]] >= 2 * score[best[1]]) else None


def remote_in(text: str) -> tuple[str, str, str] | None:
    """(owner, name, address) of the one remote that git printed in a session."""
    seen = {parse_remote_url(u): u for u in _ORIGIN.findall(text)}
    if len(seen) != 1:
        return None
    (owner, name), url = next(iter(seen.items()))
    return owner, name, url
