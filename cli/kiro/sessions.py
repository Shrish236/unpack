"""Finds Kiro session logs on this machine and the repository each one belongs to."""

from __future__ import annotations

import json
import os
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cli.git_info import GitError, get_repo_ref, get_repo_root
from cli.kiro.origins import in_crew_home
from cli.kiro.worktrees import Worktrees, looks_like_worktree, main_repo, remote_in
from cli.paths import state_dir

_UNPACK_YML_CAPTURE_RE = re.compile(r"^\s*[\"']?capture[\"']?\s*:\s*(.*?)\s*(?:\s#.*)?$", re.IGNORECASE)


def get_kiro_home(override: Path | None = None) -> Path:
    """Return the Kiro root directory (~/.kiro). Kiro V3 stores sessions under ~/.kiro/sessions."""
    if override is not None:
        return override.expanduser()
    env = os.environ.get("UNPACK_KIRO_DIR")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".kiro"


def is_internal_eval_path(workspace_path: str | Path) -> bool:
    """Anti-recursion guard: True when a Kiro session belongs to Unpack's own headless evaluator."""
    root = Path(os.path.realpath(str(state_dir())))
    try:
        candidate = Path(os.path.realpath(str(Path(workspace_path).expanduser())))
    except OSError:
        return False
    return candidate == root or root in candidate.parents


def session_logs(kiro_dir: Path | None = None) -> list[tuple[Path, int, float]]:
    """Every session folder with its log's size and time. Reads no file contents, so it is cheap."""
    found = []
    try:
        workspaces = [e for e in os.scandir(get_kiro_home(kiro_dir) / "sessions") if e.is_dir() and e.name != "cli"]
    except OSError:
        return []
    for ws in workspaces:
        try:
            entries = [e for e in os.scandir(ws.path) if e.name.startswith("sess_") and e.is_dir()]
        except OSError:
            continue
        for e in entries:
            try:
                st = os.stat(os.path.join(e.path, "messages.jsonl"))
            except OSError:
                continue
            found.append((Path(e.path), st.st_size, st.st_mtime))
    return found


def read_session(folder: Path) -> tuple[dict[str, Any], list[str], dict[str, list[str]]] | None:
    """session.json, the complete log lines, and each subagent's log. None when it can't be read yet."""
    try:
        meta = json.loads((folder / "session.json").read_text(encoding="utf-8", errors="replace"))
        raw = (folder / "messages.jsonl").read_bytes()
    except (OSError, ValueError):
        return None
    if not isinstance(meta, dict):
        return None
    raw = raw[: raw.rfind(b"\n") + 1]  # the last line may still be being written
    lines = [x for x in raw.decode("utf-8", errors="replace").split("\n") if x.strip()]
    subs = {}
    for path in (folder / "sub-executions").glob("*.jsonl"):
        try:
            subs[path.stem] = [x for x in path.read_text(encoding="utf-8", errors="replace").split("\n") if x.strip()]
        except OSError:
            continue
    for sid in dict.fromkeys(re.findall(r'"jobId": ?"(sess_[\w-]+)"', "\n".join(x for x in lines if '"job"' in x))):
        if (path := _own_subagent(folder, sid)) is not None:
            try:
                subs[sid] = [x for x in path.read_text(encoding="utf-8", errors="replace").split("\n") if x.strip()]
            except OSError:
                continue
    return meta, lines, subs


def is_subagent(meta: dict[str, Any]) -> bool:
    return meta.get("createdReason") == "subagent"


def _own_subagent(folder: Path, sid: str) -> Path | None:
    """The log of a subagent that Kiro gave a session of its own, if this session started it."""
    for other in folder.parent.parent.glob(f"*/{sid}/session.json"):
        try:
            meta = json.loads(other.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        if isinstance(meta, dict) and is_subagent(meta) and meta.get("parentSessionId") == folder.name:
            return other.parent / "messages.jsonl"
    return None


def resolve_repo_for_workspace(
    workspace_paths: list[str],
) -> tuple[Path | None, dict[str, Any] | None]:
    """Resolve the git repo root and canonical RepoRef (`owner`, `name`, `remote_url`) for a session."""
    for raw_path in workspace_paths:
        p = Path(raw_path).expanduser()
        if not p.exists():
            continue
        target = p if p.is_dir() else p.parent
        try:
            repo_root = get_repo_root(target)
        except GitError:
            continue
        return repo_root, get_repo_ref(repo_root)
    return None, None


def read_unpack_yml_mode(repo_root: Path) -> str | None:
    """Read optional `.unpack.yml` capture mode (`off` | `metadata` | `full`). Any other word counts as `off`: whoever wrote it wanted a limit."""
    cfg = repo_root / ".unpack.yml"
    if not cfg.is_file():
        return None
    try:
        for line in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
            m = _UNPACK_YML_CAPTURE_RE.match(line)
            if m:
                mode = m.group(1).strip("\"' ").lower()
                return mode if mode in ("metadata", "full") else "off"
    except OSError:
        return "off"
    return None


@dataclass(frozen=True)
class Project:
    """What a session belongs to."""

    ref: dict[str, Any]  # owner, name, default_branch, remote_url; the owner is "local" without a known remote
    root: Path | None  # none when the folder is gone, or is no project folder at all
    kind: str  # "repo": opened in it. "inside": a repository below the folder that was opened. "folder": no git here. "gone". "none".
    # "worktree": the repository of a worktree that was deleted, so what the agent had there is not known.
    worktree: str = ""  # the name of the worktree the session was opened in


def _git_root(place: Path) -> Path | None:
    try:
        return get_repo_root(place if place.is_dir() else place.parent)
    except (GitError, OSError):
        return None


def _repos_worked_in(folder: Path, text: str) -> Counter[Path]:
    """Repositories below a folder, by how often the session names a path in them."""
    found: Counter[Path] = Counter()
    root_of: dict[Path, Path | None] = {}

    def _repo_at(path: Path) -> Path | None:
        if path == folder or folder not in path.parents:
            return None
        if path not in root_of:
            root_of[path] = path if (path / ".git").exists() else _repo_at(path.parent)
        return root_of[path]

    for hit, n in Counter(re.findall(re.escape(str(folder)) + r"/([^\"'\\\n:*?<>|,;)]+)", text)).most_common(2000):
        # A repository is found at most five folders down.
        if root := _repo_at(folder.joinpath(*[p for p in hit.split("/")[:5] if p not in ("", ".", "..")])):
            found[root] += n
    if folder == Path.home():  # looking around there would make macOS ask for permissions
        return found
    try:
        near = [p for p in folder.iterdir() if p.is_dir() and not p.name.startswith(".") and p.name != "node_modules"][:200]
        near += [c for p in near if not (p / ".git").exists() for c in p.iterdir() if not c.name.startswith(".") and (c / ".git").exists()]
    except OSError:
        return found
    for p in near:
        if (p / ".git").exists() and (n := len(re.findall(r"(?<![\w./-])" + re.escape(p.relative_to(folder).as_posix()) + "/", text))):
            found[p] += n
    return found


def starter_places(folder: Path, meta: dict[str, Any]) -> list[str]:
    """The folders of the session that started this one, as a workflow does with its steps."""
    kiro = (meta.get("_meta") or {}).get("kiro") if isinstance(meta.get("_meta"), dict) else None
    server = kiro.get("serverSession") if isinstance(kiro, dict) else None
    for sid in ((server or {}).get("ownerSessionId") if isinstance(server, dict) else None, meta.get("parentSessionId"), meta.get("rootConversationId")):
        if not isinstance(sid, str) or not re.fullmatch(r"[\w-]+", sid) or sid == folder.name:
            continue
        for other in folder.parent.parent.glob(f"*/{sid}/session.json"):
            try:
                places = json.loads(other.read_text(encoding="utf-8", errors="replace")).get("workspacePaths")
            except (OSError, ValueError, AttributeError):
                continue
            if places:
                return [str(p) for p in places if p]
    return []


def find_project(places: list[str], text: Callable[[], str], worktrees: Worktrees | None = None,
                 starter: Callable[[], list[str]] = list) -> Project:
    """The repository a session worked in, or else its folder. No session is dropped for having no repository.

    `text` gives the session's log, and is asked only when the opened folders alone don't tell. `starter` gives the folders of
    the session that started this one."""
    folders = [Path(p).expanduser() for p in places if p]
    home = Path.home()

    def _repo(root: Path, kind: str, worktree: str = "") -> Project:
        main = main_repo(root)  # a worktree has files of its own, but belongs to the repository it was made from
        return Project(get_repo_ref(main or root), root, kind, worktree or (root.name if main else ""))

    roots = list(dict.fromkeys(r for p in folders if p.exists() and (r := _git_root(p))))
    if roots:
        return _repo(roots[0] if len(roots) == 1 else max(roots, key=lambda r: text().count(f"{r}/")), "repo")
    inside: Counter[Path] = Counter()
    for p in folders:
        if p.is_dir():
            inside += _repos_worked_in(p, text())
    if inside:
        return _repo(inside.most_common(1)[0][0], "inside")
    for p in folders:  # a folder that was deleted inside a repository that is still there
        if not p.exists():
            up = next((q for q in p.parents if q.exists()), home)
            if (root := _git_root(up)) and root != home and root != Path(root.anchor):
                return _repo(root, "inside", p.name if looks_like_worktree(p.relative_to(root)) else "")
    trees = worktrees or Worktrees()
    for p in folders:
        if p == home or not p.name:
            continue
        if p.is_dir():
            if root := trees.made_from(p):  # its link to the repository was removed, its folder was not
                return _repo(root, "worktree", p.name)
            if in_crew_home(p) and (root := trees.named_in(text())):  # Kiro Crew gives a run an empty folder; the work is elsewhere
                return _repo(root, "inside")
        elif root := trees.find(p, text(), starter()):
            return _repo(root, "worktree", p.name)
        elif remote := remote_in(text()):
            return Project({"owner": remote[0], "name": remote[1], "remote_url": remote[2], "default_branch": "main"}, None, "worktree", p.name)
        elif looks_like_worktree(p):
            return Project({"owner": "local", "name": "unknown-repository", "remote_url": None, "default_branch": "main"}, None, "gone", p.name)

    def _plain(name: str, root: Path | None, kind: str) -> Project:
        return Project({"owner": "local", "name": re.sub(r"\s+", "-", name)[:100], "remote_url": None, "default_branch": "main"}, root, kind)

    own = [p for p in folders if p.name and p != home]
    here = next((p for p in own if p.is_dir()), None)
    if here is not None:
        return _plain(here.name, here, "folder")
    return _plain(own[0].name, None, "gone") if own else _plain("no-project", None, "none")
