"""The website in a real browser, with a real server behind it. The steps are in web/tests/journey.mjs."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests import replay

from .conftest import ROOT, Computer, Stack, days_ago, issue_of, until

WEB = ROOT / "web"
HERE = "/opt/pw-browsers/chromium"


def _missing() -> str:
    if not shutil.which("node") or not (WEB / "node_modules/playwright-core").exists():
        return "run `npm ci` in web/ first"
    if not (WEB / "dist/index.html").exists():
        return "run `make build-ui` first"
    if not (os.environ.get("CHROME") or Path(HERE).exists() or shutil.which("google-chrome") or Path("/Applications/Google Chrome.app").exists()):
        return "it needs Chrome, or CHROME=/path/to/a/chromium"
    return ""


def test_the_website_in_a_browser(stack: Stack, computer, tmp_path) -> None:
    if why := _missing():
        assert not os.environ.get("CI"), f"CI must run this test: {why}"
        pytest.skip(why)
    laptop: Computer = computer("laptop", stack)
    laptop.clone(replay.load("custom-agent")["files"])
    stack.hub.files["main"] = replay.load("custom-agent")["files"]
    laptop.unpack("setup", "--this-computer")
    for n in range(3):
        laptop.session("custom-agent", f"sess_{n}", at=days_ago(8 - n))
    laptop.session("many-turns", at=days_ago(2))
    laptop.unpack("sync")
    web = stack.browser()
    until(lambda: issue_of(web, "rule_broken").get("has_fix"), why=lambda: stack.logs()[-3000:])
    [repo] = web.get("/api/repos").json()
    until(lambda: web.get(f"/api/repos/{repo['id']}").json()["overview"], why=lambda: stack.logs()[-3000:])

    chrome = {"CHROME": HERE} if not os.environ.get("CHROME") and Path(HERE).exists() else {}
    res = subprocess.run(["node", "tests/journey.mjs", stack.url, str(tmp_path)], cwd=WEB, env=os.environ | chrome, capture_output=True, text=True, timeout=150, check=False)
    assert res.returncode == 0, f"{res.stdout}\n{res.stderr}\nPicture: {tmp_path}/failure.png\n{stack.logs()[-2000:]}"
