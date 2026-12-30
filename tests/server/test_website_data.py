"""The answers that the website is tested with (tests/mocks/api) are what the server really says.

The website's own tests read these files. So when the server's answers change, this test fails, and after an update the website's tests
show whether it still understands them."""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
import re
from typing import Any

from sqlalchemy import select

from cli import __version__
from cli.git_info import run_git
from server.app.analysis import overview, underneath
from server.app.analysis.fix import suggest_fix
from server.app.analysis.group import group_repo
from server.app.config import settings
from server.app.db import session_scope
from server.app.models import Issue, Session
from tests import replay, two_repos

from .conftest import make_team
from .payload import days_ago, send

TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)")
RULE = ".kiro/steering/rules.md"


class Recorder:
    """Keeps answers with everything that differs in each run made the same: ids, codes and times."""

    def __init__(self) -> None:
        self.names: dict[str, str] = {}

    def _learn(self, value: Any) -> None:
        if isinstance(value, dict):
            for k, v in value.items():
                if isinstance(v, str) and (k == "id" or (k == "session" and "found_by" in value)) and v not in self.names:
                    self.names[v] = f"id-{len(self.names) + 1}"
                self._learn(v)
        elif isinstance(value, list):
            for v in value:
                self._learn(v)

    def keep(self, name: str, path: str, answer: Any, **secrets: str) -> None:
        self._learn(answer)
        for n, week in enumerate(answer.get("weeks", []) if isinstance(answer, dict) else []):
            week["week"] = ("2026-11-23", "2026-11-30")[n]
        text = json.dumps({"path": path, "answer": answer}, ensure_ascii=False).replace(f'"cli": "{__version__}"', '"cli": "0.0.0"')
        for old, new in {**self.names, **{v: k for k, v in secrets.items()}}.items():
            text = text.replace(old, new)
        replay.compare(name, json.loads(TIME.sub("2026-12-01T10:00:00Z", text)), folder="api")


def _on(day: int, minute: int) -> str:
    """Two days that are 7 apart lie in weeks next to each other, whatever day it is today."""
    return f"{days_ago(day)[:10]}T10:{minute:02}:00.000Z"


async def test_the_website_is_tested_with_real_answers(ana, ben, anon, ai, github, home, monkeypatch) -> None:
    team = await make_team("Shop", ana, ben)
    laptop = await ana.laptop(team)
    n = 0

    async def _upload(name: str, day: int, body: dict | None = None) -> str:
        """A stored session, checked by the real CLI and sent. Returns its id on the server."""
        nonlocal n
        n += 1
        mock = copy.deepcopy(replay.load(name))
        mock["session"] |= {"id": f"sess_{n}", "createdAt": _on(day, n)}
        monkeypatch.setenv("UNPACK_STATE_DIR", str(home / f"state{n}"))
        monkeypatch.setenv("UNPACK_KIRO_DIR", str(home / f"run{n}" / "kiro"))
        (home / f"run{n}").mkdir()
        made, _, _ = replay.run(home / f"run{n}", mock)
        text = json.dumps(made).replace(str(home / f"run{n}" / "shop"), replay.ROOT)
        res = await send(laptop, json.loads(text) | {"imported": False} | (body or {}), f"sess_{n}")
        assert res.status_code == 200, res.text
        return res.json()["id"]

    sid = {}
    for day, name in ((10, "custom-agent"), (10, "custom-agent"), (3, "many-turns"), (3, "false-claims"), (3, "check-taken-back"), (3, "clean-question")):
        sid[name] = await _upload(name, day)
    sid["no-text"] = await _upload("left-undone", 3, {"imported": True})
    sid["custom-agent"] = await _upload("custom-agent", 3)  # the newest one: its files are what a fix is written for
    async with session_scope() as db:
        await group_repo(db, 1)
    got = Recorder()

    async def _keep(name: str, path: str, who=ana) -> Any:
        res = await who.web.get(path)
        assert res.status_code == 200, res.text
        got.keep(name, path, res.json())
        return res.json()

    await _keep("me", "/api/me")
    await _keep("sessions", "/api/sessions?limit=50")
    [repo] = await _keep("repos", "/api/repos")
    here = f"/api/repos/{repo['id']}"

    # Tier 3: an overview, what lies underneath, and a fix for the rule that is broken again and again.
    ai.reply = {"overview": "Most sessions work on small changes. Tests are often run in a way that the rules forbid.", "patterns": [
        {"title": "Tests are run directly", "why": "The rule names no command to use instead.", "do": "Name `make test` in the rule.", "sessions": ["S1", "S7", "S8"]}]}
    assert await overview.write_overview(1) == "created"
    issue = next(i for i in (await ana.web.get(here)).json()["issues"] if i["type"] == "rule_broken")
    ai.reply = {"cases": [{"case": "C1", "what": "One test file was run to look at a failure", "group": "G1"}, {"case": "C2", "what": "A single test was run after a change", "group": "G1"},
                          {"case": "C3", "what": "The test program was called from a script", "group": "alone"}],
                "groups": [{"group": "G1", "title": "Only one test was wanted", "why": "`make test` runs everything, so the agent called the program itself.",
                            "do": "Say how to run one test."}]}
    async with session_scope() as db:
        number = (await db.execute(select(Issue.id).where(Issue.public_id == issue["id"]))).scalar_one()
    assert await underneath.look(number) == "created", ai.prompts[-1]
    ai.reply = {"kind": "edit_rule", "path": RULE, "find": "", "text": "Use `make test`, also when you check a single test.", "why": "It names the command to use."}
    raw = replay.load("custom-agent")["files"][RULE]
    assert await suggest_fix(number) == "created", ai.prompts[-1]
    await _keep("repo", here)
    at = f"/api/issues/{issue['id']}"
    found = await _keep("issue-with-fix", at)
    assert found["fix"]["diff"] and found["github_app"] and len(found["evidence"]) == 3

    # A pull request, its merge, and what changed afterwards.
    github.files["main"] = raw
    pull = await ana.web.post(f"{at}/pull", json={"fix": found["fix"]["id"]})
    assert pull.status_code == 200, pull.text
    branch = github.pulls[0]["head"]
    await _keep("issue-with-pull", at)
    github.files["m1"] = github.files[branch]
    event = json.dumps({"action": "closed", "installation": {"id": 77}, "repository": {"full_name": "acme/shop"}, "pull_request": {
        "number": 1, "html_url": "https://github.com/acme/shop/pull/1", "merged": True, "state": "closed", "merge_commit_sha": "m1"}}).encode()
    sign = "sha256=" + hmac.new(b"hook", event, hashlib.sha256).hexdigest()
    res = await anon.post("/api/v1/github/webhook", content=event, headers={"X-GitHub-Event": "pull_request", "Content-Type": "application/json", "X-Hub-Signature-256": sign})
    assert res.status_code == 204
    await _keep("issue-merged", at)

    for name in ("custom-agent", "many-turns", "false-claims", "check-taken-back", "clean-question"):
        await _keep(f"session-{name}", f"/api/sessions/{sid[name]}")
    async with session_scope() as db:  # its text has expired
        row = (await db.execute(select(Session).where(Session.public_id == sid["no-text"]))).scalar_one()
        row.blob = None
    await _keep("session-without-text", f"/api/sessions/{sid['no-text']}")

    # The account.
    made = (await ana.web.post(f"/api/teams/{team}/invites", json={})).json()
    await _keep("team-admin", f"/api/teams/{team}")
    seen = await ben.web.get(f"/api/teams/{team}")
    got.keep("team-member", f"/api/teams/{team}", seen.json())
    got.keep("invite", f"/api/teams/{team}/invites", made, inv_CODE=made["code"])
    assert (await laptop.post("/api/v1/credits", json={"days": {"2026-11-30": 4, "2026-12-01": 12.5}})).status_code == 204
    await _keep("devices", "/api/devices")
    await _keep("github", "/api/github")
    code = (await anon.post("/api/v1/device/code", json={"device_name": "work-laptop", "os": "Linux", "invite": made["code"]})).json()["user_code"]
    ask = (await ana.web.get(f"/api/device-requests/{code}")).json()
    got.keep("device-request", f"/api/device-requests/{code}", ask, **{"ABCD-EFGH": code})
    assert settings.UNPACK_BASE_URL == "https://unpack.test"


async def test_the_answers_about_two_repositories(ana, home) -> None:
    """An agent that is kept in acme/agent-hub changed files in acme/shop."""
    hub, shop = two_repos.both(home)
    laptop = await ana.laptop()
    for n in range(3):
        log = two_repos.work(shop)
        log.meta["createdAt"] = _on(3, n)
        made, _ = two_repos.run(home, two_repos.write(home, [hub], log, f"sess_{n}"))
        assert (await send(laptop, made, f"sess_{n}")).status_code == 200
    async with session_scope() as db:
        for i in (1, 2):
            await group_repo(db, i)
    got = Recorder()

    async def _keep(name: str, path: str) -> Any:
        answer = (await ana.web.get(path)).json()
        got.keep(name, path, answer, HOME=str(home), COMMIT=run_git(["rev-parse", "HEAD"], shop).strip())
        return answer

    rows = (await _keep("two-sessions", "/api/sessions?limit=50"))["sessions"]
    await _keep("two-session", f"/api/sessions/{rows[0]['id']}")
    repos = {r["name"]: r["id"] for r in await _keep("two-repos", "/api/repos")}
    page = await _keep("two-hub", f"/api/repos/{repos['acme/agent-hub']}")
    await _keep("two-shop", f"/api/repos/{repos['acme/shop']}")
    await _keep("two-issue", f"/api/issues/{next(i['id'] for i in page['issues'] if i['type'] == 'rule_broken')}")
