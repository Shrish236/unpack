"""install.sh when the website can't be built: it says why, and tries the other way. All programs that it starts are made up."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NPM_FAILS = "echo 'npm error code E403 left-pad is blocked' >&2; exit 1"
DOCKER = 'case "$1" in build) {build};; create) echo box;; cp) mkdir -p "$3"; echo made-in-docker > "$3/index.html";; esac'


@pytest.fixture
def install(tmp_path):
    def _run(node: str = "22", npm: str = "exit 0", build: str = "exit 0") -> tuple[int, str]:
        programs = {"node": f'case "$1" in -p) echo {node};; *) echo v{node}.0.0;; esac', "npm": npm, "npx": "exit 0", "docker": DOCKER.format(build=build),
                    "curl": "exit 7", "uv": "echo 'uv was reached'; exit 1"}
        for name, text in programs.items():
            (tmp_path / name).write_text(f"#!/bin/sh\necho {name} $1 >> {tmp_path}/calls\n{text}\n")
            (tmp_path / name).chmod(0o755)
        res = subprocess.run(["sh", str(ROOT / "install.sh"), "--server", "local"], capture_output=True, text=True, check=False, timeout=30,
                             env={"PATH": f"{tmp_path}:{os.environ['PATH']}", "HOME": str(tmp_path), "UNPACK_HOME": str(tmp_path / "unpack")})
        return res.returncode, res.stdout + res.stderr
    return _run


def test_docker_takes_over_when_npm_fails(install, tmp_path) -> None:
    _, out = install(npm=NPM_FAILS)
    assert "left-pad is blocked" in out and "inside Docker instead" in out
    assert "2/4" in out and "docker cp" in (tmp_path / "calls").read_text()


def test_the_reason_is_shown_when_both_ways_fail(install) -> None:
    code, out = install(npm=NPM_FAILS, build="echo 'no space left' >&2; exit 1")
    assert code == 1 and "left-pad is blocked" in out and "no space left" in out and "could not be built" in out and "2/4" not in out


def test_an_old_node_goes_to_docker_at_once(install, tmp_path) -> None:
    _, out = install(node="18", npm=NPM_FAILS)
    assert "2/4" in out and "blocked" not in out and "npm" not in (tmp_path / "calls").read_text()


def test_docker_is_not_needed_when_npm_works(install, tmp_path) -> None:
    _, out = install()
    assert "2/4" in out and "docker build" not in (tmp_path / "calls").read_text()
