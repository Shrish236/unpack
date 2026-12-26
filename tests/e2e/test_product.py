"""Long stories through the whole product, as a person lives them. Each starts with nothing."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

import httpx

from tests import replay, two_repos

from .conftest import Computer, Stack, days_ago, issue_of, until

RULE = ".kiro/steering/rules.md"


def files() -> dict[str, str]:
    return replay.load("custom-agent")["files"]


def connect_github(stack: Stack, web: httpx.Client) -> None:
    """The three steps of the button "Connect GitHub"."""
    form = web.post("/api/setup/github", json={"next": "/settings"}).json()
    back = httpx.post(form["action"], data={"manifest": form["manifest"]}).headers["location"]
    res = web.get(back)
    for _ in range(8):  # install, sign in, and back
        if not (to := res.headers.get("location")) or to == "/settings":
            break
        res = web.get(to) if to.startswith(("/", stack.url)) else httpx.get(to)
    assert web.get("/api/github").json()["account"] == "ana"


def background(laptop: Computer) -> str:
    return laptop.unpack("status").split("Background")[1].splitlines()[0]


def test_from_sessions_to_a_fix_that_helped(stack: Stack, computer) -> None:
    laptop: Computer = computer("laptop", stack)
    laptop.clone(files())
    stack.hub.files["main"] = files()
    web = stack.browser()

    # One command connects the laptop.
    out = laptop.unpack("setup", "--this-computer")
    assert "running in the background" in out and "enable --now unpack.service" in (laptop.bin / "calls.log").read_text()

    # Three sessions in which the agent broke the same rule, and one in which it did something else wrong.
    for n in range(3):
        laptop.session("custom-agent", f"sess_before_{n}", at=days_ago(9 - n))
    laptop.session("left-undone", at=days_ago(5))
    assert "sent 4" in laptop.unpack("sync")
    assert laptop.asked().count("turns") >= 2
    status = laptop.unpack("status")
    assert "4 finished" in status and "yes" in status and "To send      0" in status

    # The website shows what the laptop found.
    rows = web.get("/api/sessions").json()["sessions"]
    assert len(rows) == 4 and {r["repo"]["name"] for r in rows} == {"acme/shop"} and {r["ai"] for r in rows} == {"done"}
    detail = web.get(f"/api/sessions/{next(r['id'] for r in rows if r['title'] == 'Left undone')}").json()
    stored = json.loads((replay.MOCKS / "expected" / "left-undone.json").read_text())
    assert {(f["type"], f["title"]) for f in detail["findings"]} == {(f["type"], f["title"]) for f in stored["findings"]}
    assert detail["summary"]["summary"] == stored["summary"]["summary"] and detail["outcome"] == stored["summary"]["outcome"]
    assert {f["found_by"] for f in detail["findings"]} == {"check", "tier1"}

    # The worker groups them, writes an overview and suggests a fix.
    issue = until(lambda: (i := issue_of(web, "rule_broken")) and i["has_fix"] and i, why=lambda: stack.logs()[-3000:])
    assert issue["sessions"] == 3 and issue["level"] == "problem" and "left_undone" not in str(issue)
    [repo] = web.get("/api/repos").json()
    overview = until(lambda: web.get(f"/api/repos/{repo['id']}").json()["overview"])
    assert overview["patterns"][0]["title"] == "Tests are not run the way the rules say" and overview["patterns"][0]["sessions"] == 3
    detail = web.get(f"/api/issues/{issue['id']}").json()
    assert detail["fix"]["path"] == RULE and "+- Run tests with `make test`" in detail["fix"]["diff"] and not detail["github_app"]
    assert detail["evidence"][0]["session"]

    # Unpack opens a pull request, and only a person merges it.
    refused = web.post(f"/api/issues/{issue['id']}/pull", json={"fix": detail["fix"]["id"]})
    assert refused.status_code == 409 and refused.json()["error"]["details"]["link"].startswith("/setup")
    connect_github(stack, web)
    pull = web.post(f"/api/issues/{issue['id']}/pull", json={"fix": detail["fix"]["id"]})
    assert pull.status_code == 200, pull.text
    [opened] = stack.hub.pulls
    assert opened["base"] == "main" and stack.hub.files["main"] == files(), "main changes only by a merge"
    assert "sess_" not in opened["body"] and "loyalty" not in opened["body"], "the repository may be public"
    stack.hub.merge(1)
    assert web.get(f"/api/issues/{issue['id']}").json()["status"] == "fixed"

    # With the new rule in place the agent keeps to it, and Unpack says so.
    new = stack.hub.files["main"][RULE]
    assert new != files()[RULE]
    (laptop.repo / RULE).write_text(new)
    subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@b.c", "commit", "-qam", "rule"], cwd=laptop.repo, check=True)
    now = subprocess.run(["date", "-u", "+%Y-%m-%dT%H:%M:%S.000Z"], capture_output=True, text=True, check=True).stdout.strip()
    for n in range(3):
        laptop.session("rule-kept", f"sess_after_{n}", at=now)
    assert "sent 3" in laptop.unpack("sync")
    effect = until(lambda: (e := web.get(f"/api/issues/{issue['id']}").json()["pulls"][0]["effect"]) and e["after"]["sessions"] == 3 and e)
    assert (effect["before"]["with_problem"], effect["before"]["sessions"], effect["after"]["with_problem"]) == (3, 4, 0), effect
    assert effect["result"] in ("fixed", "improved")

    # Nothing changed since, so nothing is read or sent twice.
    asked = len(laptop.asked())
    assert "sent 0" in laptop.unpack("sync") and len(laptop.asked()) == asked


def test_deleting_and_leaving(stack: Stack, computer) -> None:
    laptop: Computer = computer("laptop", stack)
    laptop.clone(files())
    laptop.unpack("setup", "--this-computer")
    first, second = laptop.session("many-turns"), laptop.session("clean-question")
    laptop.unpack("sync")
    web = stack.browser()
    rows = {r["title"]: r["id"] for r in web.get("/api/sessions").json()["sessions"]}
    assert len(rows) == 2 and first != second
    # A dismissed result stays dismissed.
    sid = rows["Many turns"]
    f = next(x for x in web.get(f"/api/sessions/{sid}").json()["findings"] if x["type"] == "human_correction")
    assert web.patch(f"/api/sessions/{sid}/findings/{f['id']}", json={"wrong": True}).status_code == 200
    assert next(x for x in web.get(f"/api/sessions/{sid}").json()["findings"] if x["id"] == f["id"])["marked_wrong"]
    assert web.delete(f"/api/sessions/{sid}").status_code == 204
    assert [r["title"] for r in web.get("/api/sessions").json()["sessions"]] == ["Clean question"]
    assert "sent 0" in laptop.unpack("sync"), "what was deleted doesn't come back"
    assert len(json.loads(web.get("/api/me/export").content)["sessions"]) == 1

    assert "Nothing was removed" in laptop.unpack("uninstall", ok=False)
    assert "is removed" in laptop.unpack("uninstall", "--yes")
    assert not (laptop.home / "state/unpack").exists() and not (laptop.home / "conf/unpack").exists()
    assert (laptop.kiro / "sessions/k1" / second).is_dir(), "Kiro's own sessions are not touched"
    [device] = web.get("/api/devices").json()
    assert device["removed"]
    assert web.delete("/api/me", params={"confirm": "ana"}).status_code == 204
    assert web.get("/api/sessions").json()["sessions"] == []


def test_choices_about_what_leaves_the_computer(stack: Stack, computer) -> None:
    laptop: Computer = computer("laptop", stack)
    laptop.clone(files() | {".unpack.yml": "capture: metadata\n"})
    laptop.unpack("setup", "--this-computer")
    laptop.session("custom-agent")
    laptop.unpack("ignore", "acme/shop")
    assert "sent 0" in laptop.unpack("sync") and laptop.asked() == []
    laptop.unpack("ignore", "acme/shop", "--undo")
    laptop.unpack("ai", "off")
    assert "sent 1" in laptop.unpack("sync") and laptop.asked() == []
    web = stack.browser()
    [row] = web.get("/api/sessions").json()["sessions"]
    text = web.get(f"/api/sessions/{row['id']}").text
    assert row["capture_mode"] == "metadata" and row["ai"] == "off" and row["problems"] == 2
    assert "loyalty" not in text and "migrate" not in text


def test_the_background_program_survives_a_server_that_is_away(stack: Stack, computer) -> None:
    laptop: Computer = computer("laptop", stack)
    laptop.clone(files())
    laptop.unpack("setup", "--this-computer")
    stack.stop()
    p = subprocess.Popen([sys.executable, "-m", "cli", "run"], cwd=laptop.home, env=laptop.env)
    try:
        until(lambda: "not running" not in background(laptop))
        assert "already running" in laptop.unpack("run")
        laptop.session("clean-question")
        until(lambda: "To send      1" in laptop.unpack("status"), why="the result is kept while the server is away")
        stack.start()
        web = stack.browser()
        until(lambda: web.get("/api/sessions").json()["sessions"], 70, "it is sent once the server is back")
        laptop.session("left-undone")  # one more, while it runs
        until(lambda: len(web.get("/api/sessions").json()["sessions"]) == 2)
        until(lambda: all(r["ai"] == "done" for r in web.get("/api/sessions").json()["sessions"]))
    finally:
        p.terminate()
        assert p.wait(30) == 0
    assert "not running" in background(laptop)


def test_a_team_shares_problems_and_nothing_else(shared: Stack, computer) -> None:
    ana, ben, eve = (shared.browser(x) for x in ("ana", "ben", "eve"))
    team = ana.post("/api/teams", json={"name": "Shop"}).json()["id"]
    code = ana.post(f"/api/teams/{team}/invites", json={}).json()["link"].split("code=")[1]
    assert ben.post("/api/join", json={"code": code}).json()["id"] == team
    for name, web, n in (("ana-laptop", ana, 2), ("ben-laptop", ben, 1)):
        laptop: Computer = computer(name, shared)
        laptop.clone(files())
        laptop.sign_in(web, team)
        for i in range(n):
            laptop.session("custom-agent", f"sess_{name}_{i}".replace("-", "_"))
        assert f"sent {n}" in laptop.unpack("sync")
    assert [len(w.get("/api/sessions").json()["sessions"]) for w in (ana, ben, eve)] == [2, 1, 0]
    until(lambda: issue_of(ben, "rule_broken"))
    issue = issue_of(ben, "rule_broken")
    assert (issue["sessions"], issue["people"]) == (3, 2)
    seen = ben.get(f"/api/issues/{issue['id']}").json()
    assert sum(e["yours"] for e in seen["evidence"]) == 1 and sum(e["session"] is not None for e in seen["evidence"]) == 1
    assert '"ana"' not in json.dumps(seen)
    others = ana.get("/api/sessions").json()["sessions"][0]["id"]
    assert ben.get(f"/api/sessions/{others}").status_code == 404
    assert eve.get("/api/repos").json() == [] and eve.get(f"/api/issues/{issue['id']}").status_code == 404
    assert shared.browser().get("/api/sessions").status_code == 401
    # Leaving takes the sessions along.
    assert ben.delete(f"/api/teams/{team}/members/ben").status_code == 204
    assert ben.get("/api/repos").json() == []
    until(lambda: issue_of(ana, "rule_broken").get("sessions") != 3)


def test_a_request_that_is_turned_down_connects_nothing(shared: Stack, computer) -> None:
    laptop: Computer = computer("laptop", shared)
    web = shared.browser("ana")
    p = subprocess.Popen([sys.executable, "-m", "cli", "login", "--no-browser"], cwd=laptop.home, env=laptop.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    assert p.stdout
    line = next(x for x in p.stdout if "shows this code" in x)
    assert web.post(f"/api/device-requests/{line.split()[-1]}", json={"approve": False}).status_code == 200
    out, _ = p.communicate(timeout=40)
    assert p.returncode == 1 and "turned down" in out and web.get("/api/devices").json() == []


def test_an_agent_kept_in_one_repository_that_works_in_another(stack: Stack, computer) -> None:
    laptop: Computer = computer("laptop", stack)
    hub, shop = two_repos.both(laptop.home)
    laptop.kiro.mkdir()
    (laptop.home / "kiro").symlink_to(laptop.kiro)
    laptop.unpack("setup", "--this-computer")
    laptop.unpack("ai", "off")
    for n in range(3):
        log = two_repos.work(shop)
        log.meta["createdAt"] = days_ago(4 - n)
        folder = two_repos.write(laptop.home, [hub], log, f"sess_{n}")
        for f in folder.iterdir():
            os.utime(f, (time.time() - 1000,) * 2)
    assert "sent 3" in laptop.unpack("sync")
    web = stack.browser()
    rows = web.get("/api/sessions").json()["sessions"]
    assert {(r["repo"]["name"], r["custom_agent"]["name"], r["custom_agent"]["repo"]) for r in rows} == {("acme/shop", "fixer", "acme/agent-hub")}

    def _problems() -> dict[str, str]:
        found = {r["name"]: web.get(f"/api/repos/{r['id']}").json()["issues"] for r in web.get("/api/repos").json()}
        return {name: next((i["target"] for i in issues if i["type"] == "rule_broken"), "") for name, issues in found.items()}
    found = until(lambda: (p := _problems()) and all(p.values()) and p, why=lambda: stack.logs()[-3000:])
    assert "legacy" in found["acme/agent-hub"] and "gen" in found["acme/shop"]

    # The one that keeps the agent opts out. From then on, sessions that were opened in it stay on the laptop.
    laptop.unpack("ignore", "acme/agent-hub")
    log = two_repos.work(shop)
    log.meta["createdAt"] = days_ago(0.5)
    for f in two_repos.write(laptop.home, [hub], log, "sess_9").iterdir():
        os.utime(f, (time.time() - 1000,) * 2)
    laptop.unpack("sync")
    assert len(web.get("/api/sessions").json()["sessions"]) == 3
