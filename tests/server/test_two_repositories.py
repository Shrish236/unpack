"""Sessions of an agent that is kept in one repository and works in another. The laptop's part is in tests/test_two_repositories.py."""

from __future__ import annotations

import asyncio
import json
import shutil
from typing import Any

import pytest
from sqlalchemy import select, update

from server.app.analysis import fix as fixes
from server.app.analysis.group import group_repo
from server.app.db import session_scope
from server.app.models import (
    Fix,
    GuidanceFile,
    Issue,
    Job,
    PullRequest,
    Repo,
    Session,
    SessionFinding,
    SessionRepo,
    Team,
)
from tests.kiro_log import Log
from tests.two_repos import RULES, both, run, work, write

from .conftest import make_team
from .payload import days_ago, send

HUB_RULE = ".kiro/steering/team.md"


@pytest.fixture
def two(home):
    return both(home)


def made(home, opened: list, log: Log, sid: str, day: int = 3, **meta: Any) -> dict:
    """What the real laptop program sends for a session."""
    log.meta["createdAt"] = days_ago(day)
    body, _ = run(home, write(home, opened, log, sid, **meta))
    shutil.rmtree(home / "state")
    return body


async def fill(home, two, laptop, n: int = 3) -> None:
    hub, shop = two
    for i in range(n):
        body = made(home, [hub], work(shop), f"sess_{i}")
        assert (await send(laptop, body, f"sess_{i}")).status_code < 300
    await group_all()


async def group_all() -> None:
    async with session_scope() as db:
        for i in (await db.execute(select(Repo.id))).scalars().all():
            await group_repo(db, i)


async def page(who, name: str) -> dict:
    rid = next(r["id"] for r in (await who.web.get("/api/repos")).json() if r["name"] == f"acme/{name}")
    return (await who.web.get(f"/api/repos/{rid}")).json()


def broken(d: dict) -> list[dict]:
    return [i for i in d["issues"] if i["type"] == "rule_broken"]


async def test_each_problem_goes_to_the_repository_that_can_solve_it(ana, home, two) -> None:
    await fill(home, two, await ana.laptop())
    hub, shop = await page(ana, "agent-hub"), await page(ana, "shop")
    [in_hub], [in_shop] = broken(hub), broken(shop)
    assert HUB_RULE in str(in_hub) and RULES in str(in_shop)
    assert "agent-hub:" not in str(in_hub), "a repository's own page tells its own paths"
    assert (in_hub["sessions"], in_shop["sessions"]) == (3, 3)
    async with session_scope() as db:
        saved = {(r, p) for r, p in await db.execute(select(Repo.name, GuidanceFile.path).join(Repo, Repo.id == GuidanceFile.repo_id))}
    assert {("agent-hub", HUB_RULE), ("agent-hub", ".kiro/skills/deploy/SKILL.md"), ("shop", RULES)} <= saved
    assert not [p for _, p in saved if ":" in p]


async def test_the_session_page_names_both(ana, home, two) -> None:
    await fill(home, two, await ana.laptop(), 1)
    [row] = (await ana.web.get("/api/sessions")).json()["sessions"]
    assert row["repo"]["name"] == "acme/shop" and row["custom_agent"] == {"name": "fixer", "repo": "acme/agent-hub"}
    d = (await ana.web.get(f"/api/sessions/{row['id']}")).json()
    [other] = d["other_repos"]
    assert (other["name"], other["agent"], other["opened"], other["changed"]) == ("acme/agent-hub", True, True, 0) and other["id"]
    of = {(f["of"] or {}).get("name"): f["not_opened"] for f in d["findings"] if f["type"] == "rule_broken"}
    assert of == {"acme/agent-hub": False, None: True}


async def test_the_agents_repository_shows_how_its_agents_do_elsewhere(ana, home, two) -> None:
    hub, _ = two
    laptop = await ana.laptop()
    await fill(home, two, laptop, 2)
    await send(laptop, made(home, [hub], Log().user("Tidy").edit(f"{hub}/Makefile", "a", "b").say("Done.").end(), "sess_own"), "sess_own")
    rows = {r["name"]: r for r in (await ana.web.get("/api/repos")).json()}
    assert (rows["acme/agent-hub"]["sessions_30d"], rows["acme/agent-hub"]["elsewhere_30d"], rows["acme/shop"]["sessions_30d"]) == (1, 2, 2)
    d = await page(ana, "agent-hub")
    assert d["elsewhere"] == 2 and d["checked"] == 3
    [fixer] = [a for a in d["agents"] if a["name"]]
    assert (fixer["name"], fixer["here"], fixer["sessions"], {r["name"]: r["sessions"] for r in fixer["repos"]}) == ("fixer", True, 2, {"acme/shop": 2})
    files = {f["path"]: f for f in d["guidance"]["files"]}
    assert files[HUB_RULE]["loaded"] == 2 and files[HUB_RULE]["broken"] == 2
    assert {a["agent"]: a["loaded"] for a in files[HUB_RULE]["by_agent"]}["fixer"] == 2
    own = await page(ana, "shop")
    assert own["elsewhere"] == 0 and own["agents"][0]["home"] == "acme/agent-hub" and not own["agents"][0]["here"]
    [rule] = [f for f in own["guidance"]["files"] if f["path"] == RULES]
    assert (rule["not_opened"], rule["available"]) == (2, 0), "it never reached the agent, so it can't count as not used"
    hub_id = rows["acme/agent-hub"]["id"]
    assert len((await ana.web.get(f"/api/sessions?repo={hub_id}")).json()["sessions"]) == 3


async def test_the_fix_and_its_pull_request_go_to_the_agents_repository(ana, home, two, ai, github) -> None:
    await fill(home, two, await ana.laptop())
    [issue] = broken(await page(ana, "agent-hub"))
    ai.reply = {"kind": "edit_rule", "path": HUB_RULE, "find": "Never edit files in `legacy/`.", "text": "Never edit files in `legacy/`, in any repository.", "why": "Clearer."}
    async with session_scope() as db:
        number = (await db.execute(select(Issue.id).where(Issue.public_id == issue["id"]))).scalar_one()
    assert await fixes.suggest_fix(number) == "created"
    d = (await ana.web.get(f"/api/issues/{issue['id']}")).json()
    assert d["fix"]["path"] == HUB_RULE and {e["worked_in"] for e in d["evidence"]} == {"acme/shop"} and {e["agent"] for e in d["evidence"]} == {"fixer"}
    github.repo, github.files = "acme/agent-hub", {"main": (two[0] / HUB_RULE).read_text()}
    res = await ana.web.post(f"/api/issues/{issue['id']}/pull", json={"fix": d["fix"]["id"]})
    assert res.status_code == 200, res.text
    assert "in any repository" in github.files[github.pulls[0]["head"]]
    assert "used the agents or rules of this repository" in github.pulls[0]["body"] and "shop" not in github.pulls[0]["body"], "where they worked may be private"


async def test_a_rule_that_was_never_given_needs_no_new_wording(ana, home, two, ai) -> None:
    await fill(home, two, await ana.laptop())
    [issue] = broken(await page(ana, "shop"))
    async with session_scope() as db:
        number = (await db.execute(select(Issue.id).where(Issue.public_id == issue["id"]))).scalar_one()
    for _ in range(2):
        assert await fixes.suggest_fix(number) == "none"
    fix = (await ana.web.get(f"/api/issues/{issue['id']}")).json()["fix"]
    assert fix["kind"] == "none" and "opened" in fix["why"] and ai.prompts == []


async def test_before_and_after_counts_sessions_that_worked_elsewhere(ana, home, two) -> None:
    hub, shop = two
    laptop = await ana.laptop()
    await fill(home, two, laptop)
    [issue] = broken(await page(ana, "agent-hub"))
    old, new = (hub / HUB_RULE).read_text(), "Never edit files in `legacy/`, ever.\n"
    async with session_scope() as db:
        row = (await db.execute(select(Issue).where(Issue.public_id == issue["id"]))).scalar_one()
        row.status = "fixed"
        fix = Fix(issue_id=row.id, public_id="f1", path=HUB_RULE, kind="edit_rule", body={"why": "", "op": "append", "find": "", "text": "x"}, base_hash=fixes.file_hash(old))
        db.add(fix)
        await db.flush()
        db.add(PullRequest(issue_id=row.id, fix_id=fix.id, public_id="p1", path=HUB_RULE, branch="b", state="merged", number=1, url="https://x.test",
                           new_hash=fixes.file_hash(new), opened_by=ana.id, merged_at=row.last_seen))
    (hub / HUB_RULE).write_text(new)
    good = Log().user("Fix the price").tool("str_replace", {"path": f"{shop}/src/a.py", "oldStr": "1", "newStr": "2"}).sh(f"cd {shop} && make test", "1 passed").say("Done.").end()
    good.meta["agentMode"] = "fixer"
    for i in range(10, 13):
        await send(laptop, made(home, [hub], good, f"sess_{i}", 1), f"sess_{i}")
    effect = (await ana.web.get(f"/api/issues/{issue['id']}")).json()["pulls"][0]["effect"]
    assert (effect["before"]["sessions"], effect["after"]["sessions"], effect["result"]) == (3, 3, "fixed")


async def test_another_teams_repository_is_never_touched(ana, ben, home, two) -> None:
    """The team takes only repositories of one owner. What a session says about others stays with the session."""
    team = await make_team("Shop", ana)
    async with session_scope() as db:
        await db.execute(update(Team).where(Team.public_id == team).values(repo_owners=["acme"]))
    body = made(home, [two[0]], work(two[1]), "sess_0")
    text = json.loads(json.dumps(body).replace("acme/agent-hub", "secret/agent-hub"))
    text["others"][0]["owner"] = "secret"
    await send(await ana.laptop(team), text, "sess_0")
    async with session_scope() as db:
        assert [r.name for r in (await db.execute(select(Repo))).scalars()] == ["shop"]
        assert (await db.execute(select(SessionRepo))).first() is None
        assert None in (await db.execute(select(SessionFinding.repo_id))).scalars().all()
    [row] = (await ana.web.get("/api/sessions")).json()["sessions"]
    d = (await ana.web.get(f"/api/sessions/{row['id']}")).json()
    assert d["other_repos"][0]["name"] == "secret/agent-hub" and d["other_repos"][0]["id"] is None
    assert len([f for f in d["findings"] if f["type"] == "rule_broken"]) == 2, "the person still sees it"
    # The same two repositories in two teams stay four.
    await send(await ben.laptop(), made(home, [two[0]], work(two[1]), "sess_b"), "sess_b")
    assert {r["name"] for r in (await ben.web.get("/api/repos")).json()} == {"acme/shop", "acme/agent-hub"}
    assert {r["name"] for r in (await ana.web.get("/api/repos")).json()} == {"acme/shop"}


async def test_an_update_and_a_deletion_reach_both_repositories(ana, home, two) -> None:
    _, shop = two
    laptop = await ana.laptop()
    await fill(home, two, laptop)
    assert broken(await page(ana, "agent-hub"))
    plain = work(shop, "")  # the same session, now known to have had nothing to do with the hub
    await send(laptop, made(home, [shop], plain, "sess_0"), "sess_0")
    async with session_scope() as db:
        assert len((await db.execute(select(SessionRepo))).all()) == 2
        ids = {n: i for n, i in await db.execute(select(Repo.name, Repo.id))}
        await db.execute(Job.__table__.delete())
    for s in (await ana.web.get("/api/sessions")).json()["sessions"]:
        await ana.web.delete(f"/api/sessions/{s['id']}")
    async with session_scope() as db:
        jobs = [j for t, j in await db.execute(select(Job.type, Job.payload)) if t == "group_repo"]
        assert {v for j in jobs for v in j.values()} == set(ids.values()), "both are counted again"
        assert (await db.execute(select(SessionRepo))).first() is None and (await db.execute(select(Session))).first() is None
    await group_all()
    async with session_scope() as db:
        assert (await db.execute(select(Issue))).first() is None


async def test_dismissing_a_problem_counts_in_the_repository_that_holds_the_rule(ana, home, two) -> None:
    await fill(home, two, await ana.laptop())
    for s in (await ana.web.get("/api/sessions")).json()["sessions"]:
        d = (await ana.web.get(f"/api/sessions/{s['id']}")).json()
        [f] = [f for f in d["findings"] if f["of"]]
        assert f["repeated"], "it links to the page of its problem"
        await ana.web.patch(f"/api/sessions/{s['id']}/findings/{f['id']}", json={"wrong": True})
    await group_all()
    assert broken(await page(ana, "agent-hub")) == [] and broken(await page(ana, "shop"))


async def test_sessions_that_name_the_same_two_repositories_can_arrive_together(ana, home, two) -> None:
    laptop = await ana.laptop()
    bodies = {}
    for i in range(12):
        body = made(home, [two[0]], work(two[1]), f"sess_{i}")
        if i % 2:
            body["repo"], body["others"][0] = {k: v for k, v in body["others"][0].items() if k not in ("opened", "changed", "commands")}, body["others"][0] | body["repo"]
        bodies[f"sess_{i}"] = body
    done = await asyncio.gather(*(send(laptop, b, i) for i, b in bodies.items()))
    assert {r.status_code for r in done} == {done[0].status_code} and done[0].status_code < 300, [r.text for r in done]


async def test_checks_that_run_again_keep_both_repositories(ana, home, two) -> None:
    from server.app.analysis.reanalyse import analyse_repo_job

    await fill(home, two, await ana.laptop())
    before = [(i["title"], i["sessions"]) for n in ("agent-hub", "shop") for i in (await page(ana, n))["issues"]]
    async with session_scope() as db:
        for f in (await db.execute(select(SessionFinding))).scalars():
            await db.delete(f)
        await db.execute(update(Session).values(versions={"checks": {}}))
        ids = (await db.execute(select(Repo.id))).scalars().all()
    for i in ids:
        await analyse_repo_job({"repo_id": i, "after": 0})
    await group_all()
    after = [(i["title"], i["sessions"]) for n in ("agent-hub", "shop") for i in (await page(ana, n))["issues"]]
    assert after == before and before
