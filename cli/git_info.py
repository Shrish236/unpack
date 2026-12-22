"""Finds the repository a session worked in."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any


class GitError(RuntimeError):
    """Raised when a required git command fails."""


def run_git_bytes(args: list[str], cwd: Path | None = None, check: bool = True) -> bytes:
    """Run git and return raw stdout bytes."""
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        check=False,
    )
    if check and proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise GitError(f"git {' '.join(args)} failed: {err}")
    return proc.stdout


def run_git(args: list[str], cwd: Path | None = None, check: bool = True) -> str:
    """Run git and return UTF-8 decoded stdout."""
    return run_git_bytes(args, cwd=cwd, check=check).decode("utf-8", errors="replace")


def get_repo_root(cwd: Path | None = None) -> Path:
    """Return canonical realpath to the git repository root."""
    raw = run_git(["rev-parse", "--show-toplevel"], cwd=cwd).strip()
    return Path(os.path.realpath(raw))


def parse_remote_url(remote_url: str, fallback_name: str = "repo") -> tuple[str, str]:
    """Extract (owner, name) from SSH, HTTPS, or local git remote URLs."""
    cleaned = remote_url.strip().rstrip("/")
    cleaned = cleaned.removesuffix(".git")

    # git@github.com:owner/name
    scp_match = re.match(r"^[^@]+@[^:]+:(.+)$", cleaned)
    if scp_match:
        path_part = scp_match.group(1).strip("/")
        segments = [s for s in path_part.split("/") if s]
        if len(segments) >= 2:
            return segments[-2], segments[-1]
        if len(segments) == 1:
            return "local", segments[0]

    # https://github.com/owner/name or ssh://git@github.com/owner/name
    url_match = re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://[^/]+/(.+)$", cleaned)
    if url_match:
        path_part = url_match.group(1).strip("/")
        segments = [s for s in path_part.split("/") if s]
        if len(segments) >= 2:
            return segments[-2], segments[-1]
        if len(segments) == 1:
            return "local", segments[0]

    # Local filesystem path (e.g. /tmp/bare/owner/repo)
    segments = [s for s in Path(cleaned).parts if s not in ("/", "\\")]
    if len(segments) >= 2:
        return segments[-2], segments[-1]
    if len(segments) == 1:
        return "local", segments[0]
    return "local", fallback_name


def detect_default_branch(repo_root: Path) -> str:
    """Detect the repository default branch from origin/HEAD or common branch names."""
    proc = subprocess.run(
        ["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0:
        ref = proc.stdout.strip()
        if ref.startswith("origin/"):
            return ref.removeprefix("origin/")
        if ref:
            return ref

    for candidate in ("origin/main", "origin/master", "main", "master"):
        if _ref_exists(repo_root, candidate):
            return candidate.removeprefix("origin/")
    return "main"


def get_repo_ref(
    repo_root: Path, default_branch_override: str | None = None
) -> dict[str, Any]:
    """Build RepoRef matching contract/schema/ingest_payload.json."""
    remote_url: str | None = None
    proc = subprocess.run(
        ["git", "remote", "get-url", "origin"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        remote_url = proc.stdout.strip()

    if remote_url:
        owner, name = parse_remote_url(remote_url, fallback_name=repo_root.name)
    else:
        owner, name = "local", repo_root.name

    default_branch = default_branch_override or detect_default_branch(repo_root)
    return {
        "owner": owner,
        "name": name,
        "remote_url": remote_url,
        "default_branch": default_branch,
    }


def commit_at(root: Path, when: float) -> str | None:
    """The commit that was checked out at a past time. None when git can't tell.

    HEAD's own log knows it exactly, even if the agent has committed since. Older sessions fall back to the history."""
    def _git(*args: str) -> tuple[str, str]:
        res = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, errors="replace", timeout=20, check=False)
        return (res.stdout.strip() if res.returncode == 0 else ""), res.stderr

    commit, warned = _git("rev-parse", "--verify", "--quiet", f"HEAD@{{{int(when)} +0000}}")
    if not commit or "only goes back" in warned:
        commit = _git("rev-list", "-1", f"--before={int(when)}", "HEAD")[0]
    return commit if re.fullmatch(r"[0-9a-f]{40,64}", commit) else None


def current_branch(root: Path) -> str | None:
    return run_git(["symbolic-ref", "--short", "-q", "HEAD"], cwd=root, check=False).strip() or None


def _ref_exists(repo_root: Path, ref: str) -> bool:
    proc = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", ref],
        cwd=str(repo_root),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return proc.returncode == 0
