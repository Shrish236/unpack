"""install.sh when the website can't be built: it says why, and tries the other way. All programs that it starts are made up."""

from __future__ import annotations

import os
import subprocess
import sys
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


@pytest.mark.parametrize("harness", ["claude-code", "other", "cursor"])
def test_nothing_is_built_for_a_harness_that_is_not_supported(tmp_path, harness) -> None:
    for name, text in {"docker": "exit 0", "curl": "exit 7", "npm": f"touch {tmp_path}/built", "uv": f'while [ "$1" != python ]; do shift; done; shift; exec {sys.executable} "$@"'}.items():
        (tmp_path / name).write_text(f"#!/bin/sh\n{text}\n")
        (tmp_path / name).chmod(0o755)
    env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "HOME": str(tmp_path), "UNPACK_HOME": str(tmp_path / "unpack")}
    res = subprocess.run(["sh", str(ROOT / "install.sh"), "--server", "local", "--harness", harness], capture_output=True, text=True, check=False, timeout=30, env=env)
    assert res.returncode == 1 and "1/4" not in res.stdout and not (tmp_path / "built").exists()
    assert {"claude-code": "still in progress", "other": "is planned", "cursor": "needs one of these"}[harness] in res.stdout + res.stderr


def test_the_questions_run_on_their_own_with_python_alone(tmp_path) -> None:
    """As the install scripts run them: with other options, with none, and without any library."""
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path)}
    for args, code in (([], 0), (["--only", "acme/shop"], 0), (["--harness", "other"], 3), (["--harness=claude-code"], 3), (["--harness"], 3)):
        res = subprocess.run([sys.executable, "-S", "-m", "cli.harness", *args], cwd=ROOT, env=env, capture_output=True, text=True, check=False, timeout=30)
        assert (res.returncode, "Traceback" in res.stderr) == (code, False), (args, res.stderr)


def test_the_installer_of_a_server_asks_before_it_uses_the_new_version() -> None:
    text = (ROOT / "packaging/install.sh").read_text()
    assert text.index("-I -m cli.harness") < text.index('NEW=""\n') < text.index("ln -sfn")
