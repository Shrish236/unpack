"""Repeated problems, suggested fixes, pull requests and before/after."""

from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json

import httpx
import pytest
from sqlalchemy import select

from server.app import services
from server.app.analysis import fix as fixes
from server.app.analysis import llm
from server.app.analysis.compare import compare
from server.app.analysis.group import group_repo
from server.app.config import settings
from server.app.db import session_scope
from server.app.github.service import GitHubService
from server.app.models import AISpend, Fix, Issue
from tests.kiro_log import SNAPSHOT, STEERING, Log

from .conftest import make_team
from .payload import clean, rule_break, send, upload

RAW = "---\ninclusion: always\n---\n" + STEERING["text"]


def _snapshot(raw: str = RAW, inclusion: str = "always") -> dict:
    snap = copy.deepcopy(SNAPSHOT)
    snap["steering"][0] |= {"content_hash": fixes.file_hash(raw), "text": raw.split("---\n", 2)[2], "inclusion": inclusion}
    return snap


@pytest.fixture
def ai(monkeypatch):
    """A made-up AI service. Tests set `ai.reply`."""
    class AI:
        def __init__(self) -> None:
            self.reply: dict = {}
            self.prompts: list[str] = []

        def handle(self, request: httpx.Request) -> httpx.Response:
            self.prompts.append(json.loads(request.content)["messages"][0]["content"])
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(self.reply)}}],
                                             "usage": {"prompt_tokens": 1000, "completion_tokens": 100}})

    made = AI()
    monkeypatch.setattr(settings, "LLM_API_KEY", "k")
    llm.set_transport(httpx.MockTransport(made.handle))
    yield made
    llm.set_transport(None)


GOOD = {"kind": "edit_rule", "path": ".kiro/steering/rules.md", "find": "Never call pytest directly.",
        "text": "Never call pytest directly, also when checking a single test: `make test` sets up the environment first.", "why": "It closes the gap."}


async def _issue(ana, ben, n: int = 3, **kw) -> str:
    team = await make_team("Shop", ana, ben)
    for i in range(n):
        who = (ana, ben)[i % 2]
        await send(await who.laptop(team), upload(rule_break(f"2026-12-0{i + 1}T10:00:00Z"), sid=f"sess_{i}", snapshot=_snapshot(), **kw), f"sess_{i}")
    async with session_scope() as db:
        await group_repo(db, 1)
    issues = (await _repo(ana))["issues"]
    return issues[0]["id"] if issues else ""


async def _repo(who) -> dict:
    rid = (await who.web.get("/api/repos")).json()[0]["id"]
    return (await who.web.get(f"/api/repos/{rid}")).json()


async def test_grouping_across_laptops_and_never_across_teams(ana, ben, eve) -> None:
    assert await _issue(ana, ben, 2) == ""
    await send(await eve.laptop(), upload(rule_break(), sid="sess_e"), "sess_e")
    async with session_scope() as db:
        await group_repo(db, 1)
        await group_repo(db, 2)
    assert (await _repo(ana))["issues"] == [] and (await _repo(eve))["issues"] == []
    team_laptop = await ben.laptop((await ana.web.get("/api/repos")).json()[0]["team"]["id"])
    await send(team_laptop, upload(rule_break(), sid="sess_9"), "sess_9")
    for _ in range(2):  # the same input gives the same groups
        async with session_scope() as db:
            await group_repo(db, 1)
        [issue] = (await _repo(ana))["issues"]
        assert (issue["sessions"], issue["people"], issue["type"]) == (3, 2, "rule_broken")


async def test_two_costly_sessions_are_enough(ana, ben, monkeypatch) -> None:
    monkeypatch.setattr(settings, "ISSUE_COSTLY_CREDITS", 0.0001)
    team = await make_team("Shop", ana)
    laptop = await ana.laptop(team)
    for i in range(2):
        body = upload(rule_break(), sid=f"sess_{i}")
        body["findings"][0]["cost"] = {"credits": 50.0, "tokens": None, "basis": "upper_limit"}
        await send(laptop, body, f"sess_{i}")
    async with session_scope() as db:
        await group_repo(db, 1)
    [issue] = (await _repo(ana))["issues"]
    assert issue["credits"] < 1, "a problem can't cost more than its sessions did"


async def test_ignored_issue_returns_only_when_it_keeps_happening(ana, ben) -> None:
    iid = await _issue(ana, ben)
    await ana.web.patch(f"/api/issues/{iid}", json={"status": "ignored"})
    laptop = await ana.laptop((await ana.web.get("/api/repos")).json()[0]["team"]["id"])
    seen = []
    for i in range(10, 13):
        await send(laptop, upload(rule_break(), sid=f"sess_{i}"), f"sess_{i}")
        async with session_scope() as db:
            await group_repo(db, 1)
        seen.append((await _repo(ana))["issues"][0]["status"])
    assert seen == ["ignored", "ignored", "open"]
    assert (await _repo(ana))["issues"][0]["id"] == iid


async def test_upload_queues_grouping_and_worker_makes_a_fix(ana, ben, ai) -> None:
    from server.app.jobs import queue
    from server.app.jobs.handlers import dispatch

    settings.GROUP_DELAY_SECONDS, old = 0, settings.GROUP_DELAY_SECONDS
    try:
        team = await make_team("Shop", ana)
        laptop = await ana.laptop(team)
        for i in range(3):
            await send(laptop, upload(rule_break(), sid=f"sess_{i}", snapshot=_snapshot()), f"sess_{i}")
        ai.reply = GOOD
        done = []
        while job := await queue.claim():
            await dispatch(job["type"], job["payload"])
            await queue.finish(job["id"])
            done.append(job["type"])
        assert done == ["group_repo", "suggest_fix"]
    finally:
        settings.GROUP_DELAY_SECONDS = old
    iid = (await _repo(ana))["issues"][0]["id"]
    fix = (await ana.web.get(f"/api/issues/{iid}")).json()["fix"]
    assert "+- Run tests with `make test`. Never call pytest directly, also when" in fix["diff"] and not fix["outdated"]
    assert "ana" not in ai.prompts[0].lower().split()
    async with session_scope() as db:
        assert 0 < (await db.execute(select(AISpend.usd))).scalar_one() < 0.01


@pytest.mark.parametrize(("change", "reason"), [
    ({"path": "src/pricing.py"}, "guidance"), ({"path": ".kiro/steering/../../x.md"}, "guidance"), ({"path": ".kiro/steering/none.md"}, "exist"),
    ({"find": "No such text."}, "exactly once"), ({"text": "Run `make lint-all` first."}, "not known"), ({"text": "x" * 800}, "short"),
    ({"find": "", "text": "Never add new dependencies to it."}, "repeats"), ({"find": "", "text": "Always add new dependencies."}, "contradicts"),
    ({"text": "See https://evil.example"}, "links"),
])
def test_bad_fixes_are_not_shown(change, reason) -> None:
    a = GOOD | change
    op = {"op": "replace" if a["find"] else "append", "find": a["find"], "text": a["text"]}
    files = {".kiro/steering/rules.md": _snapshot()["steering"][0]}
    assert reason in (fixes.problems_with(op, a["path"], files, {"make": ["test"]}, "") or "")
    assert fixes.problems_with({"op": "replace", "find": GOOD["find"], "text": GOOD["text"]}, GOOD["path"], files, {"make": ["test"]}, "") is None


async def test_a_replaced_list_line_stays_a_list_line(ana, ben, ai) -> None:
    iid = await _issue(ana, ben)
    ai.reply = GOOD | {"find": "- Run tests with `make test`. Never call pytest directly.", "text": "Run tests with `make test`, never with pytest."}
    assert await fixes.suggest_fix(1) == "created"
    assert "+- Run tests with `make test`, never" in (await ana.web.get(f"/api/issues/{iid}")).json()["fix"]["diff"]


async def test_wording_that_code_cannot_check_is_asked_for_again_once(ana, ben, ai) -> None:
    await _issue(ana, ben)
    ai.reply = GOOD | {"text": "Tests go through `make test`, whatever the size of the change."}
    assert await fixes.suggest_fix(1) == "created" and len(ai.prompts) == 2 and "can no longer check the rule" in ai.prompts[1]


async def test_a_newer_session_without_guidance_does_not_hide_the_rules(ana, ben, ai) -> None:
    await _issue(ana, ben)
    team = (await ana.web.get("/api/repos")).json()[0]["team"]["id"]
    await send(await ana.laptop(team), upload(clean("2026-12-10T10:00:00Z"), sid="sess_later", snapshot=None), "sess_later")
    ai.reply = GOOD
    assert await fixes.suggest_fix(1) == "created"


async def test_rejected_answer_is_retried_once_then_dropped(ana, ben, ai) -> None:
    iid = await _issue(ana, ben)
    ai.reply = GOOD | {"text": "Run `make everything` first."}
    assert await fixes.suggest_fix(1) == "rejected" and len(ai.prompts) == 2
    fix = (await ana.web.get(f"/api/issues/{iid}")).json()["fix"]
    assert fix["kind"] == "none" and "everything" not in str(fix)
    assert await fixes.suggest_fix(1) == "none" and len(ai.prompts) == 2  # not asked again for nothing
    assert (await ana.web.post(f"/api/issues/{iid}/pull", json={"fix": fix["id"]})).status_code == 404
    ai.reply = GOOD
    assert await fixes.suggest_fix(1, force=True) == "created"


async def test_ai_limit_and_off(ana, ben, ai, monkeypatch) -> None:
    await _issue(ana, ben)
    monkeypatch.setattr(settings, "LLM_MONTHLY_USD_PER_TEAM", 0.000001)
    assert await fixes.suggest_fix(1) == "off" and ai.prompts == []
    monkeypatch.setattr(settings, "LLM_API_KEY", "")
    assert await fixes.suggest_fix(1) == "off"
    assert len((await _repo(ana))["issues"]) == 1


async def test_rule_that_was_never_loaded_gets_a_loading_fix(ana, ben, ai) -> None:
    team = await make_team("Shop", ana)
    laptop = await ana.laptop(team)
    raw = RAW.replace("always", "manual")
    for i in range(3):
        body = upload(rule_break(), sid=f"sess_{i}", snapshot=_snapshot(raw, "manual"))
        for f in body["findings"]:
            if f["type"] == "rule_broken":
                f["data"]["loaded"] = "not_loaded"
        await send(laptop, body, f"sess_{i}")
    async with session_scope() as db:
        await group_repo(db, 1)
    assert await fixes.suggest_fix(1) == "created" and ai.prompts == []
    iid = (await _repo(ana))["issues"][0]["id"]
    fix = (await ana.web.get(f"/api/issues/{iid}")).json()["fix"]
    assert "-inclusion: manual" in fix["diff"] and "+inclusion: always" in fix["diff"]
    assert fixes.apply(raw, {"op": "always_load"}) == RAW


class GitHub:
    """Just enough of GitHub's API."""

    def __init__(self, raw: str = RAW) -> None:
        self.files = {"main": raw}
        self.pulls: list[dict] = []
        self.calls: list[str] = []
        self.installed, self.permission, self.user_id = True, "write", 101
        self.refuse_branch = False
        self.errors: dict[str, int] = {}  # a part of the address -> the error it answers with

    def handle(self, req: httpx.Request) -> httpx.Response:
        path, body = req.url.path, json.loads(req.content or b"{}")
        self.calls.append(f"{req.method} {path}")
        for part, code in self.errors.items():
            if part in f"{req.method} {path}":
                return httpx.Response(code, json={})
        base = "/repos/acme/shop"
        if path == f"{base}/installation":
            return httpx.Response(200 if self.installed else 404, json={"id": 77})
        if path.endswith("/access_tokens"):
            return httpx.Response(201, json={"token": "t", "expires_at": "2099-01-01T00:00:00Z"})
        if "/collaborators/" in path:
            return httpx.Response(200, json={"permission": self.permission, "user": {"id": self.user_id}})
        if path == base:
            return httpx.Response(200, json={"default_branch": "main"})
        if path == f"{base}/git/ref/heads/main":
            return httpx.Response(200, json={"object": {"sha": "main"}})
        if path == f"{base}/git/refs":
            name = body["ref"].removeprefix("refs/heads/")
            if name in self.files or self.refuse_branch:
                return httpx.Response(422, json={})
            self.files[name] = self.files["main"]
            return httpx.Response(201, json={})
        if "/contents/" in path and req.method == "GET":
            ref = req.url.params["ref"]
            if ref not in self.files:
                return httpx.Response(404, json={})
            return httpx.Response(200, json={"content": base64.b64encode(self.files[ref].encode()).decode(), "sha": "blob"})
        if "/contents/" in path:
            assert body["branch"] != "main"
            self.files[body["branch"]] = base64.b64decode(body["content"]).decode()
            return httpx.Response(200, json={})
        if path == f"{base}/pulls" and req.method == "POST":
            self.pulls.append(body)
            return httpx.Response(201, json={"number": len(self.pulls), "html_url": f"https://github.com/acme/shop/pull/{len(self.pulls)}"})
        if path == f"{base}/pulls":
            head = req.url.params["head"].removeprefix("acme:")
            return httpx.Response(200, json=[{"number": n, "html_url": f"https://github.com/acme/shop/pull/{n}"} for n, p in enumerate(self.pulls, 1) if p["head"] == head])
        return httpx.Response(500, json={"unexpected": path})


@pytest.fixture
def github(monkeypatch, tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    hub = GitHub()
    monkeypatch.setattr(settings, "GITHUB_APP_ID", "1")
    monkeypatch.setattr(settings, "GITHUB_WEBHOOK_SECRET", "hook")
    (tmp_path / "app.pem").write_text(pem)
    monkeypatch.setattr(settings, "GITHUB_APP_PRIVATE_KEY_PATH", str(tmp_path / "app.pem"))
    services.set_github(GitHubService("https://api.github.test", "1", pem, httpx.MockTransport(hub.handle)))
    yield hub
    services.set_github(None)


async def _with_fix(ana, ben, ai) -> tuple[str, str]:
    iid = await _issue(ana, ben)
    ai.reply = GOOD
    assert await fixes.suggest_fix(1) == "created"
    return iid, (await ana.web.get(f"/api/issues/{iid}")).json()["fix"]["id"]


async def test_pull_request_is_opened_once_and_holds_no_session_text(ana, ben, ai, github) -> None:
    iid, fid = await _with_fix(ana, ben, ai)
    first = await ana.web.post(f"/api/issues/{iid}/pull", json={"fix": fid, "text": "Use `make test`, even for one test."})
    assert first.status_code == 200, first.text
    second = await ana.web.post(f"/api/issues/{iid}/pull", json={"fix": fid})
    assert first.json() == second.json() and len(github.pulls) == 1
    branch = github.pulls[0]["head"]
    assert github.files["main"] == RAW and "even for one test" in github.files[branch] and github.files[branch].startswith("---\n")
    assert "Check the tests" not in github.pulls[0]["body"] and "ana" not in github.pulls[0]["body"]
    assert not [c for c in github.calls if "merge" in c]


@pytest.mark.parametrize(("change", "code"), [
    ({"installed": False}, "app_not_installed"), ({"permission": "read"}, "no_write_access"), ({"user_id": 5}, "no_write_access"),
    ({"files": {"main": RAW + "- One more.\n"}}, "file_changed"), ({"files": {}}, "file_changed"), ({"refuse_branch": True}, "refused"),
    ({"errors": {"/collaborators/": 404}}, "no_write_access"), ({"errors": {"/installation": 401}}, "app_not_set_up"), ({"errors": {"PUT ": 403}}, "no_permission"),
    ({"errors": {"PUT ": 409}}, "github_unavailable"), ({"errors": {"POST /repos/acme/shop/pulls": 422}}, "refused"),
])
async def test_clear_reasons_when_a_pull_request_is_not_possible(ana, ben, ai, github, change, code) -> None:
    iid, fid = await _with_fix(ana, ben, ai)
    for k, v in change.items():
        setattr(github, k, v)
    res = await ana.web.post(f"/api/issues/{iid}/pull", json={"fix": fid})
    assert res.json()["error"]["code"] == code and github.pulls == []
    github.__init__()  # once the reason is gone, the same button works
    assert (await ana.web.post(f"/api/issues/{iid}/pull", json={"fix": fid})).status_code == 200


async def test_merge_is_followed_and_compared(ana, ben, ai, github, anon) -> None:
    iid, fid = await _with_fix(ana, ben, ai)
    await ana.web.post(f"/api/issues/{iid}/pull", json={"fix": fid})
    merged = RAW.replace("directly.", "directly, ever.", 1)
    github.files["m1"] = merged  # a person edited it before merging
    event = json.dumps({"action": "closed", "installation": {"id": 77}, "repository": {"full_name": "acme/shop"}, "pull_request": {
        "number": 1, "html_url": "https://github.com/acme/shop/pull/1", "merged": True, "state": "closed", "merge_commit_sha": "m1"}}).encode()
    head = {"X-GitHub-Event": "pull_request", "Content-Type": "application/json"}
    fake = await anon.post("/api/v1/github/webhook", content=event, headers=head | {"X-Hub-Signature-256": "sha256=00"})
    assert fake.status_code == 401
    assert (await ana.web.get(f"/api/issues/{iid}")).json()["pulls"][0]["state"] == "open"
    good = "sha256=" + hmac.new(b"hook", event, hashlib.sha256).hexdigest()
    assert (await anon.post("/api/v1/github/webhook", content=event, headers=head | {"X-Hub-Signature-256": good})).status_code == 204
    issue = (await ana.web.get(f"/api/issues/{iid}")).json()
    assert issue["status"] == "fixed" and issue["pulls"][0]["effect"]["result"] == "not_enough_data" and issue["needed"] == 3

    laptop = await ana.laptop((await ana.web.get("/api/repos")).json()[0]["team"]["id"])
    for i in range(20, 27):  # still the old file: these stay on the "before" side, whatever their date
        await send(laptop, upload(rule_break(), sid=f"sess_{i}", snapshot=_snapshot()), f"sess_{i}")
    for i in range(40, 52):
        await send(laptop, upload(clean(), sid=f"sess_{i}", snapshot=_snapshot(merged)), f"sess_{i}")
    await send(laptop, upload(clean(), sid="sess_60", snapshot=None), "sess_60")
    effect = (await ana.web.get(f"/api/issues/{iid}")).json()["pulls"][0]["effect"]
    assert effect["result"] == "fixed" and effect["before"]["sessions"] == 10 and effect["after"]["sessions"] == 12
    assert effect["left_out"]["version_unknown"] == 1
    async with session_scope() as db:
        await group_repo(db, 1)
        assert (await db.execute(select(Issue.status))).scalar_one() == "fixed"


def _rows(hits: int, n: int, model: str = "m", **kw) -> list[dict]:
    return [{"hit": i < hits, "agent": "kiro", "model": model, "kind": "changes files", "outcome": "verified", "credits": 1.0, "turns": 2,
             "corrections": 0, "failed_calls": 0, "others": {}} | kw for i in range(n)]


def test_before_and_after_results() -> None:
    assert compare(_rows(12, 20), _rows(1, 20))["result"] == "improved"
    assert compare(_rows(1, 20), _rows(12, 20))["result"] == "got_worse"
    assert compare(_rows(12, 20, "opus, sonnet"), _rows(1, 20, "sonnet, opus"))["notes"] == []  # the same two models
    assert "different models" in compare(_rows(12, 20, "opus, sonnet"), _rows(1, 20, "opus"))["notes"][0]
    assert compare(_rows(6, 20), _rows(6, 20))["result"] == "still_happens"
    assert compare(_rows(6, 20), _rows(4, 20))["result"] == "still_happens"
    sure = compare(_rows(3, 3), _rows(0, 3))
    assert sure["result"] == "fixed" and not sure["notes"]
    early = compare(_rows(3, 10), _rows(0, 3))
    assert early["result"] == "fixed" and "early answer" in early["notes"][0]
    assert compare(_rows(3, 10), _rows(0, 2))["result"] == "not_enough_data"
    assert compare(_rows(3, 3), _rows(3, 3))["result"] == "still_happens"
    assert compare(_rows(0, 5), _rows(0, 5))["result"] == "not_enough_data"
    mixed = compare(_rows(12, 20), _rows(1, 20) + _rows(0, 9, "other"))
    assert mixed["after"]["sessions"] == 20 and "9 sessions were left out" in mixed["notes"][0]
    other_model = compare(_rows(12, 20), _rows(0, 20, "other"))
    assert other_model["result"] == "fixed" and "different models" in other_model["notes"][0]
    shift = compare(_rows(6, 10, "a") + _rows(6, 30, "b"), _rows(0, 30, "a") + _rows(0, 10, "b"))
    assert any("mix of models" in n for n in shift["notes"])
    other = compare(_rows(12, 20, others={"AGENTS.md": "1"}), _rows(1, 20, others={"AGENTS.md": "2"}))
    assert any("AGENTS.md" in n for n in other["notes"])


def test_no_real_change_is_rarely_called_one() -> None:
    import random

    rng = random.Random(7)
    wrong = 0
    for _ in range(1000):
        a, b = (sum(rng.random() < 0.3 for _ in range(25)) for _ in range(2))
        wrong += compare(_rows(a, 25), _rows(b, 25))["result"] in ("improved", "got_worse")
    assert wrong / 1000 < 0.07


async def test_a_merged_fix_that_does_not_work_opens_the_problem_again(ana, ben, ai, github) -> None:
    from server.app.models import PullRequest

    iid, fid = await _with_fix(ana, ben, ai)
    await ana.web.post(f"/api/issues/{iid}/pull", json={"fix": fid})
    merged = RAW.replace("directly.", "directly, ever.", 1)
    async with session_scope() as db:
        pr = (await db.execute(select(PullRequest))).scalar_one()
        pr.state, pr.new_hash = "merged", fixes.file_hash(merged)
        (await db.execute(select(Issue).where(Issue.public_id == iid))).scalar_one().status = "fixed"
    laptop = await ana.laptop((await ana.web.get("/api/repos")).json()[0]["team"]["id"])
    for i, want in ((40, "fixed"), (41, "fixed"), (42, "open")):
        await send(laptop, upload(rule_break(), sid=f"sess_{i}", snapshot=_snapshot(merged)), f"sess_{i}")
        async with session_scope() as db:
            await group_repo(db, 1)
            assert (await db.execute(select(Issue.status).where(Issue.public_id == iid))).scalar_one() == want
    issue = (await ana.web.get(f"/api/issues/{iid}")).json()
    assert issue["pulls"][0]["effect"]["result"] == "still_happens" and issue["evidence"][0]["found_by"] == "check"


async def test_results_stored_with_an_older_key_keep_their_issue(ana, ben, ai, github) -> None:
    from server.app.models import SessionFinding

    iid, _ = await _with_fix(ana, ben, ai)
    async with session_scope() as db:
        issue = (await db.execute(select(Issue).where(Issue.public_id == iid))).scalar_one()
        for f in (await db.execute(select(SessionFinding).where(SessionFinding.group_key == issue.group_key))).scalars():
            f.group_key = "old"
        issue.group_key = "old"
    async with session_scope() as db:
        await group_repo(db, 1)
    issue = (await ana.web.get(f"/api/issues/{iid}")).json()
    assert issue["sessions"] == 3 and issue["fix"]


def test_a_rule_must_stay_checkable() -> None:
    from unpack_core.rules import split_rules

    path = ".kiro/steering/rules.md"
    rule = next(r for r in split_rules({"path": path, "text": "- Never call `pytest` directly.\n"}) if r.checkable).as_dict()
    assert fixes.rule_stays(rule, "- Never call `pytest` directly, use `make test`.\n", path)
    assert not fixes.rule_stays(rule, "- Tests have their own way here.\n", path)


async def test_daily_credits_follow_the_server_until_chosen(ana, monkeypatch) -> None:
    laptop = await ana.laptop(await make_team("Shop", ana))
    monkeypatch.setattr(settings, "DAILY_CREDITS", 70.0)
    assert (await ana.web.get("/api/me")).json()["settings"]["daily_credits"] == 70
    assert (await laptop.get("/api/v1/cli/config")).json()["daily_credits"] == 70
    await ana.web.patch("/api/me/settings", json={"daily_credits": 150})
    assert (await laptop.get("/api/v1/cli/config")).json()["daily_credits"] == 150


async def _work() -> list[str]:
    from server.app.jobs import queue
    from server.app.jobs.handlers import dispatch

    done = []
    while job := await queue.claim():
        await dispatch(job["type"], job["payload"])
        await queue.finish(job["id"])
        done.append(job["type"])
    return done


async def test_analyse_again_redoes_one_repository(ana, ben, ai, monkeypatch) -> None:
    from server.app.analysis import reanalyse

    iid = await _issue(ana, ben)
    ai.reply = GOOD
    await fixes.suggest_fix(1)
    await _work()
    monkeypatch.setattr(reanalyse, "BATCH", 2)
    rid = (await ana.web.get("/api/repos")).json()[0]["id"]

    async def again() -> list[str]:
        for _ in range(2):  # a second press while it runs changes nothing
            assert (await ben.web.post(f"/api/repos/{rid}/analyse")).status_code == 200
        assert (await _repo(ana))["analysing"] is True
        done = await _work()
        assert (await _repo(ana))["analysing"] is False
        return done

    async def fix() -> dict:
        return (await ana.web.get(f"/api/issues/{iid}")).json()["fix"]

    ai.reply = GOOD | {"text": "Never call pytest directly. Use `make test` for a single test as well."}
    assert await again() == ["analyse_repo", "analyse_repo", "repo_overview", "suggest_fix"]
    better = await fix()
    assert "single test as well" in better["text"]
    ai.reply = {"kind": "none", "why": "no idea"}  # a worse answer doesn't replace a good one
    await again()
    assert (await fix())["id"] == better["id"]
    async with session_scope() as db:
        assert [i.sessions for i in (await db.execute(select(Issue))).scalars()] == [3]


async def _header_issue(ana, path: str, raw: str, kind: str, log=None) -> tuple[str, dict]:
    """Three sessions with one guidance file, sent the way a laptop does. Returns the issue about its loading."""
    from unpack_core.guidance import read_file

    laptop = await ana.laptop(await make_team("Shop", ana))
    item = {"path": path, "kind": kind, "scope": "workspace", "content_hash": fixes.file_hash(raw)} | read_file(raw, kind=kind, path=path)
    snap = {"steering": [], "skills": [], "repo_docs": [], "mcp_servers": []}
    snap["skills" if kind == "skill" else "steering"] = [item]
    for i in range(3):
        await send(laptop, upload(log or rule_break(), sid=f"sess_{i}", snapshot=snap), f"sess_{i}")
    async with session_scope() as db:
        await group_repo(db, 1)
    (issue,) = (await _repo(ana))["issues"]
    return issue["id"], item


SKILL_PATH = ".kiro/skills/deploy/SKILL.md"


@pytest.mark.parametrize(("path", "kind", "raw", "want"), [
    (SKILL_PATH, "skill", "---\nname: Deploy It\ndescription: Use when deploying\n---\nGo\n", '+name: "deploy"'),
    (SKILL_PATH, "skill", "\n---\nname: deploy\ndescription: Use when deploying\n---\nGo\n", '+name: "deploy"'),
    (".kiro/steering/m.md", "steering", "---\ninclusion: auto\ndescription: Mail: use for mail\n---\nGo\n", '+description: "Mail: use for mail"'),
    (".kiro/steering/m.md", "steering", '---\ninclusion: filematch\nfileMatchPattern: "**/*.py"\n---\nGo\n', '+inclusion: "fileMatch"'),
])
async def test_header_mistakes_are_mended_without_ai(ana, ai, path, kind, raw, want) -> None:
    from unpack_core.guidance import read_file

    iid, _ = await _header_issue(ana, path, raw, kind)
    assert await fixes.suggest_fix(1) == "created" and ai.prompts == []
    assert await fixes.suggest_fix(1) == "unchanged"
    fix = (await ana.web.get(f"/api/issues/{iid}")).json()["fix"]
    assert want in fix["diff"] and not fix["by_ai"]
    async with session_scope() as db:
        body = (await db.execute(select(Fix.body))).scalar_one()
    after = read_file(fixes.apply(raw, body), kind=kind, path=path)
    assert after["loads"] in ("on_description", "on_match") and not after["problem"]


async def test_missing_description_is_written_by_ai_and_checked(ana, ai) -> None:
    raw = "---\nname: deploy\n---\nDeploy the shop with `make deploy`. Then check the shop status page.\n"
    iid, _ = await _header_issue(ana, SKILL_PATH, raw, "skill")
    ai.reply = {"description": "Something else entirely https://bad.example"}
    assert await fixes.suggest_fix(1) == "none"
    ai.reply = {"description": 'How to deploy the shop. Use when: someone asks to "deploy" or release.'}
    assert await fixes.suggest_fix(1, force=True) == "created"
    fix = (await ana.web.get(f"/api/issues/{iid}")).json()["fix"]
    assert fix["kind"] == "write_description" and fix["editable"] and fix["by_ai"] and "+description:" in fix["diff"]


async def test_what_only_a_person_can_mend_is_explained(ana, ai) -> None:
    iid, _ = await _header_issue(ana, ".kiro/skills/x/deploy/SKILL.md", "---\nname: deploy\ndescription: Use it\n---\nGo\n", "skill")
    assert await fixes.suggest_fix(1) == "none" and ai.prompts == []
    fix = (await ana.web.get(f"/api/issues/{iid}")).json()["fix"]
    assert "Move the skill's folder" in fix["why"]


async def test_narrow_pattern_gets_a_wider_one(ana, ai) -> None:
    raw = '---\ninclusion: fileMatch\nfileMatchPattern: "*.py"\n---\nGo\n'
    log = Log()
    log.user("Check it").steering("AGENTS.md").read("src/deep/a.py").say("ok").end()
    iid, _ = await _header_issue(ana, ".kiro/steering/m.md", raw, "steering", log)
    assert await fixes.suggest_fix(1) == "created" and ai.prompts == []
    assert '+fileMatchPattern: "**/*.py"' in (await ana.web.get(f"/api/issues/{iid}")).json()["fix"]["diff"]


def _add(body: dict, kind: str, target: str = "", severity: str = "problem", **more) -> None:
    from unpack_core.schema import Finding

    n = len(body["findings"]) + 1
    body["findings"].append(Finding(type=kind, check=kind, check_version=1, title=f"{kind} {target}", target=target, severity=severity, steps=[n], **more).model_dump())


async def _many(ana, n: int, fill, **kw) -> dict:
    laptop = await ana.laptop(await make_team("Shop", ana))
    for i in range(n):
        body = upload(clean(f"2026-12-{i % 27 + 1:02}T10:00:00Z"), sid=f"sess_{i}", **kw)
        body["findings"] = []
        fill(i, body)
        assert (await send(laptop, body, f"sess_{i}")).status_code == 200
    async with session_scope() as db:
        await group_repo(db, 1)
    return await _repo(ana)


async def test_small_things_are_collated_when_they_are_common(ana) -> None:
    def fill(i: int, body: dict) -> None:
        _add(body, "untested_edit", f"src/{i}.py", "info")
        if i < 4:
            _add(body, "repeated_failure", f"npm test -- {i // 2}")  # another command each time, the same habit
            _add(body, "repeated_read", "a.py", "info")  # 4 of 50 sessions is chance
        if i < 3:
            _add(body, "skill_partly_followed", "release", "question", verdict="real_problem", verdict_reason="Steps are missing.")
        if 10 <= i < 16:
            _add(body, "skill_not_loaded", "deploy", "question")
        if 20 <= i < 40:
            _add(body, "rewritten_later", "x.py", "info", verdict="justified")
        if i == 45:
            _add(body, "outside_limits", "once.py")

    repo = await _many(ana, 50, fill)
    got = {i["type"]: i for i in repo["issues"]}
    assert {k: (i["level"], i["sessions"]) for k, i in got.items()} == {
        "repeated_failure": ("problem", 4), "skill_partly_followed": ("problem", 3), "untested_edit": ("habit", 50), "skill_not_loaded": ("maybe", 6)}
    assert [i["level"] for i in repo["issues"]] == ["problem", "problem", "habit", "maybe"]
    assert got["skill_partly_followed"]["detail"]["confirmed"] == 3 and got["untested_edit"]["detail"]["of"] == 50
    assert got["repeated_failure"]["detail"]["mostly"] == [{"what": "npm test -- 0", "sessions": 2}, {"what": "npm test -- 1", "sessions": 2}]
    assert (await ana.web.get("/api/repos")).json()[0]["issues"] == 3
    issue = (await ana.web.get(f"/api/issues/{got['untested_edit']['id']}")).json()
    assert len(issue["evidence"]) == 50, "the page of a habit shows its cases"


async def test_all_tiers_are_collated_and_dismissed_results_are_not(ana) -> None:
    def fill(i: int, body: dict) -> None:
        kind = ("partly", "different", "extra")[i % 3]
        _add(body, "drift", kind, confidence="ai_review", verdict="real_problem", data={"kind": kind})
        _add(body, "false_claim", "tests_pass", confidence="ai_review", verdict="real_problem", data={"claim": "tests_pass"})
        _add(body, "rule_broken", "x", "info")  # the person asked for it
        _add(body, "guidance_never_loads", "~/.kiro/steering/mine.md", "info")  # a personal file

    repo = await _many(ana, 3, fill)
    assert {i["type"]: i["detail"]["found_by"] for i in repo["issues"]} == {"drift": {"tier2": 3}, "false_claim": {"tier1": 3}}


async def test_a_session_says_which_of_its_problems_the_repository_has_again_and_again(ana, ben, ai) -> None:
    iid = await _issue(ana, ben)
    sid = (await ana.web.get("/api/sessions")).json()["sessions"][0]["id"]

    async def _known() -> list:
        return [f["repeated"] for f in (await ana.web.get(f"/api/sessions/{sid}")).json()["findings"] if f["type"] == "rule_broken"]

    [known] = await _known()
    assert known["id"] == iid and known["sessions"] >= 3 and not known["has_fix"]
    ai.reply = GOOD
    assert await fixes.suggest_fix(1) == "created"
    assert (await _known())[0]["has_fix"]
    found = next(f for f in (await ana.web.get(f"/api/sessions/{sid}")).json()["findings"] if f["type"] == "rule_broken")
    await ana.web.patch(f"/api/sessions/{sid}/findings/{found['id']}", json={"wrong": True})
    assert await _known() == [None], "what was dismissed is no case of it"


async def test_what_the_ai_review_took_back_counts_nowhere(ana) -> None:
    def fill(i: int, body: dict) -> None:
        _add(body, "ends_with_failing_tests", "make test", verdict="wrong", verdict_reason="They passed in E9.")

    repo = await _many(ana, 3, fill)
    assert repo["issues"] == []
    row = (await ana.web.get("/api/sessions")).json()["sessions"][0]
    assert row["problems"] == 0
    kept = [f for f in (await ana.web.get(f"/api/sessions/{row['id']}")).json()["findings"] if f["verdict"] == "wrong"]
    assert kept and not kept[0]["counts"] and kept[0]["verdict_reason"] == "They passed in E9."


async def test_what_was_said_about_one_command_does_not_hide_the_habit(ana) -> None:
    from server.app.models import SessionFinding

    await _many(ana, 3, lambda i, body: _add(body, "repeated_failure", "ls x"))
    async with session_scope() as db:  # as an older version stored it
        issue = (await db.execute(select(Issue))).scalar_one()
        issue.group_key, issue.target, issue.status = "old", "ls x", "wrong"
        for f in (await db.execute(select(SessionFinding))).scalars():
            f.group_key = "old"
    async with session_scope() as db:
        await group_repo(db, 1)
    [issue] = (await _repo(ana))["issues"]
    assert issue["status"] == "open" and issue["target"] == ""


async def test_overview_names_only_patterns_with_enough_sessions(ana, ben, ai) -> None:
    from server.app.analysis import overview

    def fill(i: int, body: dict) -> None:
        body["summary"] |= {"goal": f"Change invoice {i}", "main_cause": "The tax table was not known.", "written_by": "ai"}

    ai.reply = {"overview": "Mostly invoices.", "patterns": [
        {"title": "Tax rules are guessed", "why": "Nobody wrote them down.", "do": "Add a rule file.", "sessions": ["S1", "S2", 3, "S99"]},
        {"title": "Seen twice", "why": "Chance.", "do": "", "sessions": ["S1", "S1", "S2"]}]}
    await _many(ana, 4, fill, ai="done")
    async with session_scope() as db:
        await overview.queue_overview(db, 1)
    assert "repo_overview" in await _work()
    got = (await _repo(ana))["overview"]
    assert [(p["title"], p["sessions"], len(p["yours"])) for p in got["patterns"]] == [("Tax rules are guessed", 3, 3)] and got["read"] == 4
    assert "Change invoice 3" in ai.prompts[-1] and "The tax table" in ai.prompts[-1]
    async with session_scope() as db:
        await overview.queue_overview(db, 1)  # nothing new since
    assert await _work() == []
    sid = got["patterns"][0]["yours"][0]["id"]
    await ana.web.delete(f"/api/sessions/{sid}")
    assert (await _repo(ana))["overview"]["patterns"] == [], "it rested on a session that is gone"


@pytest.mark.parametrize("wrong", [{"overview": ""}, {"overview": "S1 went badly."}, {"nothing": 1}])
async def test_an_overview_that_breaks_the_form_is_asked_for_twice_and_never_shown(ana, ai, wrong, monkeypatch) -> None:
    from server.app.analysis import overview

    assert await overview.write_overview(1) == "too_few"
    await _many(ana, 4, lambda i, body: None, ai="done")
    with monkeypatch.context() as m:
        m.setattr(settings, "ISSUE_MIN_SESSIONS", 5)
        assert await overview.write_overview(1) == "too_few" and ai.prompts == []
    ai.reply = wrong
    assert await overview.write_overview(1) == "rejected" and len(ai.prompts) == 2 and "rejected" in ai.prompts[1]
    assert not (await _repo(ana)).get("overview")


async def test_an_overview_of_long_sessions_stays_within_its_budget(ana, ai, monkeypatch) -> None:
    from server.app.analysis import overview

    def fill(i: int, body: dict) -> None:
        body["summary"] |= {"goal": f"Goal {i} " + "long " * 100, "main_cause": "cause " * 90, "written_by": "ai"}
    await _many(ana, 5, fill, ai="done")
    monkeypatch.setattr(overview, "BUDGET", 2500)
    ai.reply = {"overview": "Mostly invoices.", "patterns": []}
    assert await overview.write_overview(1) == "created"
    assert all(f"Goal {i} " in ai.prompts[0] for i in range(5)) and len(ai.prompts[0]) < 2500 + len(overview.PROMPT) + 6500


async def test_a_try_that_stopped_half_way_is_finished_with_the_same_branch(ana, ben, ai, github, monkeypatch) -> None:
    iid, fid = await _with_fix(ana, ben, ai)

    async def _press() -> httpx.Response:
        return await ana.web.post(f"/api/issues/{iid}/pull", json={"fix": fid})
    github.errors = {"PUT ": 409}  # the branch is there, the change is not
    assert (await _press()).status_code == 503
    github.errors = {"POST /repos/acme/shop/pulls": 409}  # the change is there, the pull request is not
    assert (await _press()).status_code == 503
    github.errors = {}
    assert (await _press()).status_code == 200 and len(github.pulls) == 1 and len(github.files) == 2


async def test_a_branch_with_the_work_of_someone_else_is_left_alone(ana, ben, ai, github) -> None:
    iid, fid = await _with_fix(ana, ben, ai)
    github.errors = {"PUT ": 409}
    await ana.web.post(f"/api/issues/{iid}/pull", json={"fix": fid})
    github.errors = {}
    [branch] = [b for b in github.files if b != "main"]
    github.files[branch] = "something of a person"
    res = await ana.web.post(f"/api/issues/{iid}/pull", json={"fix": fid})
    assert res.json()["error"]["code"] == "refused" and github.files[branch] == "something of a person" and github.pulls == []


async def test_a_closed_pull_request_can_be_followed_by_a_new_one(ana, ben, ai, github) -> None:
    from server.app.github.pulls import follow_pulls_job

    iid, fid = await _with_fix(ana, ben, ai)
    await ana.web.post(f"/api/issues/{iid}/pull", json={"fix": fid})
    real = github.handle

    def _closed(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/repos/acme/shop/pulls/1":
            return httpx.Response(github.errors.get("one", 200), json={"number": 1, "state": "closed", "merged": False, "html_url": "https://github.com/acme/shop/pull/1"})
        return real(req)
    services._github.http = httpx.AsyncClient(base_url="https://api.github.test", transport=httpx.MockTransport(_closed))

    async def _state() -> str:
        return (await ana.web.get(f"/api/issues/{iid}")).json()["pulls"][0]["state"]
    github.errors = {"one": 404}
    await follow_pulls_job({})
    assert await _state() == "open", "an error of GitHub changes nothing"
    github.errors = {}
    await follow_pulls_job({})
    issue = (await ana.web.get(f"/api/issues/{iid}")).json()
    assert issue["pulls"][0]["state"] == "closed" and issue["status"] == "open"


async def test_ai_that_sees_nothing_to_write_is_not_asked_again_soon(ana, ben, ai) -> None:
    await _issue(ana, ben)
    ai.reply = {"kind": "none", "why": "It is clear already."}
    assert await fixes.suggest_fix(1) == "none" and await fixes.suggest_fix(1) == "none" and len(ai.prompts) == 1
    ai.reply = GOOD
    assert await fixes.suggest_fix(1, force=True) == "created" and len(ai.prompts) == 2
    ai.reply = {"kind": "none"}
    assert await fixes.suggest_fix(1, fresh=True) == "unchanged", "a worse answer never replaces a good one"


@pytest.mark.parametrize(("status", "body", "says"), [
    (500, {}, "answered 500"), (200, {"choices": []}, "failed"), (200, {"choices": [{"message": {"content": " "}}]}, "empty answer"),
])
async def test_ai_service_that_fails_says_why(ana, ai, monkeypatch, status, body, says) -> None:
    llm.set_transport(httpx.MockTransport(lambda _: httpx.Response(status, json=body)))
    with pytest.raises(llm.NoAI, match=says):
        await llm.ask(1, "Q")
