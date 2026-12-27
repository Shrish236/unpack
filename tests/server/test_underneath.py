"""What lies underneath a repeated problem, and files that are loaded without need."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from server.app.analysis import fix as fixes
from server.app.analysis import underneath
from server.app.analysis.group import group_repo
from server.app.db import session_scope
from server.app.models import Issue
from tests.kiro_log import Log
from unpack_core.guidance import read_file

from .conftest import make_team
from .payload import clean, days_ago, send, upload
from .test_issues import _add, _many, _repo

CASES = {"cases": [
    {"case": "C1", "what": "Prices were shown in dollars", "group": "G1"}, {"case": "C2", "what": "The total was in dollars", "group": "G1"},
    {"case": "C3", "what": "A file was put in the wrong folder", "group": "alone"}, {"case": "C4", "what": "Nobody knows", "group": "unclear"}],
    "groups": [{"group": "G1", "title": "The currency is not written down", "why": "Both used dollars.", "do": "Write the currency in a rule."}]}


def _corrected(i: int, body: dict) -> None:
    body["summary"]["goal"] = f"Goal {i}"
    _add(body, "human_correction", detail=f"No, not like that, {i}", verdict="real_problem")


async def _look(**kw) -> str:
    async with session_scope() as db:
        number = (await db.execute(select(Issue.id))).scalar_one()
    return await underneath.look(number, **kw)


async def test_cases_are_sorted_by_what_lies_underneath(ana, ai) -> None:
    repo = await _many(ana, 4, _corrected)
    assert repo["issues"][0]["under"] is None
    ai.reply = CASES
    assert await _look() == "created" and await _look() == "unchanged", "it is asked for again only after more sessions"
    assert "C1 | human_correction . No, not like that, 3 | The session's goal: Goal 3" in ai.prompts[0] and len(ai.prompts) == 1
    [row] = (await _repo(ana))["issues"]
    assert row["under"] == {"read": 4, "repeated": 2, "once": 1, "unclear": 1, "groups": [{"title": "The currency is not written down", "sessions": 2}]}
    under = (await ana.web.get(f"/api/issues/{row['id']}")).json()["under"]
    [group] = under["groups"]
    assert (group["sessions"], group["do"], [c["what"] for c in group["cases"]]) == (2, "Write the currency in a rule.", ["Prices were shown in dollars", "The total was in dollars"])
    assert [c["what"] for c in under["once"]] == ["A file was put in the wrong folder"] and all(c["session"] for c in under["once"])


async def test_a_deleted_session_takes_its_case_along(ana, ai) -> None:
    await _many(ana, 4, _corrected)
    ai.reply = CASES
    await _look()
    newest = (await ana.web.get("/api/sessions")).json()["sessions"][0]
    [row] = (await _repo(ana))["issues"]
    await ana.web.delete(f"/api/sessions/{newest['id']}")
    for stage in ("at once", "after grouping"):
        under = (await ana.web.get(f"/api/issues/{row['id']}")).json()["under"]
        assert (under["read"], under["groups"], [c["what"] for c in under["once"]]) == (
            3, [], ["The total was in dollars", "A file was put in the wrong folder"]), f"{stage}: a group of one is no group"
        async with session_scope() as db:
            await group_repo(db, 1)
            assert "Prices" not in str((await db.execute(select(Issue.under))).scalar_one())


async def test_only_the_own_sessions_are_linked(ana, ben, ai) -> None:
    team = await make_team("Shop", ana, ben)
    for i, who in enumerate((ana, ana, ben, ben)):
        body = upload(clean(days_ago(9 - i)), sid=f"sess_{i}")
        body["findings"] = []
        _corrected(i, body)
        await send(await who.laptop(team), body, f"sess_{i}")
    async with session_scope() as db:
        await group_repo(db, 1)
    ai.reply = CASES
    await _look()
    [row] = (await _repo(ana))["issues"]
    under = (await ana.web.get(f"/api/issues/{row['id']}")).json()["under"]
    assert [c["session"] for c in under["groups"][0]["cases"]] == [None, None] and under["once"][0]["session"]


def test_the_shares_always_add_up() -> None:
    ids = [11, 12, 13, 14, 15]
    made = underneath.check({"cases": [
        {"case": "C1", "what": "a", "group": "G1"}, {"case": "C1", "what": "again", "group": "G2"}, {"case": 2, "what": "b", "group": "G1"},
        {"case": "C3", "what": "c", "group": "G2"}, {"case": "C4", "what": "", "group": "alone"}, {"case": "C77", "what": "x", "group": "G1"}],
        "groups": [{"group": "G1", "title": "t", "why": "w"}, {"group": "G2", "title": "of one", "why": "w"}]}, ids) | {"at": ""}
    s = underneath.shares(made)
    assert s is not None and (s["read"], s["repeated"], len(s["once"]), s["unclear"]) == (5, 2, 1, 2), "a case without words or without a place is unclear"


@pytest.mark.parametrize("wrong", [
    {}, {"cases": [{"case": "C1", "what": "a", "group": "alone"}]},
    CASES | {"groups": [CASES["groups"][0] | {"why": "C1 and C2 are alike."}]},
    {"cases": [{"case": f"C{n}", "what": "a", "group": f"G{n % 7}"} for n in range(1, 15)], "groups": [{"group": f"G{n}", "title": "t", "why": "w"} for n in range(7)]},
])
async def test_an_answer_that_breaks_the_form_is_never_shown(ana, ai, wrong) -> None:
    await _many(ana, 14 if len(wrong.get("groups", [])) == 7 else 4, _corrected)
    ai.reply = wrong
    assert await _look() == "rejected" and len(ai.prompts) == 2 and "was rejected" in ai.prompts[1]
    assert (await _repo(ana))["issues"][0]["under"] is None


async def test_nothing_in_common_is_said_and_told_to_the_fix(ana, ai, monkeypatch) -> None:
    await _many(ana, 4, _corrected)
    ai.reply = {"cases": [{"case": f"C{n}", "what": f"Reason {n}", "group": "alone"} for n in range(1, 5)], "groups": []}
    await _look()
    [row] = (await _repo(ana))["issues"]
    assert row["under"] == {"read": 4, "repeated": 0, "once": 4, "unclear": 0, "groups": []}
    ai.reply = {"kind": "none", "why": "Each was different."}
    await fixes.suggest_fix(1)
    assert "each case had a cause of its own" in ai.prompts[-1]


async def test_the_fix_is_written_for_the_most_common_cause(ana, ai) -> None:
    await _many(ana, 5, _corrected)
    ai.reply = CASES | {"cases": [{"case": f"C{n}", "what": f"w{n}", "group": "G1" if n > 3 else "alone"} for n in range(1, 6)]}
    await fixes.suggest_fix_job({"issue_id": 1})
    asked = ai.prompts[1]
    assert "The currency is not written down (2 of 5): Both used dollars." in asked
    assert asked.index("like that, 1") < asked.index("like that, 4") and "like that, 3" not in asked, "examples of that cause come first"


@pytest.mark.parametrize(("kind", "target"), [("guidance_never_loads", ".kiro/steering/a.md"), ("mcp_failing", "jira")])
async def test_a_problem_that_names_its_cause_is_not_taken_apart(ana, ai, kind, target) -> None:
    repo = await _many(ana, 3, lambda i, body: _add(body, kind, target))
    assert await _look(force=True) == "unchanged" and ai.prompts == []
    assert (await ana.web.get(f"/api/issues/{repo['issues'][0]['id']}")).json()["compares"] is False


async def test_without_ai_nothing_is_made_up(ana) -> None:
    await _many(ana, 3, _corrected)
    assert await _look() == "off" and (await _repo(ana))["issues"][0]["under"] is None


# Loaded without need

MAIL = ".kiro/steering/mail.md"
TEXT = "# Mail templates\nEvery mail in src/mail has a subject and a footer. " + "Write mails in short sentences. " * 25
RAW = "---\ninclusion: always\n---\n" + TEXT


def _snap(path: str = MAIL, raw: str = RAW, **more) -> dict:
    kind = "skill" if path.endswith("SKILL.md") else "steering"
    item = {"path": path, "kind": kind, "scope": "workspace", "content_hash": fixes.file_hash(raw)} | read_file(raw, kind=kind, path=path) | more
    return {"steering": [], "skills": [], "repo_docs": [], "mcp_servers": []} | {"skills" if kind == "skill" else "steering": [item]}


async def _loads(ana, n: int, unneeded: int, path: str = MAIL, prompts: int = 10, scope: str = "workspace", given_by: str = "", **kw) -> dict:
    """`n` sessions that loaded the file, the first `unneeded` of them without need."""
    laptop = await ana.laptop(await make_team("Shop", ana))
    for i in range(n):
        log = Log()
        log.meta["createdAt"] = days_ago(12 - i)
        if path.endswith("SKILL.md"):
            log.user("Check the tests").read(path).say("Done.").end()
        else:
            log.user("Check the tests").steering(path).say("Done.").end()
        body = upload(log, sid=f"sess_{i}", snapshot=_snap(path, **kw), ai="done")
        body["versions"]["prompts"], body["findings"] = prompts, []
        body["summary"] |= {"goal": f"Goal {i}", "files_changed": ["web/a.css"] if i < unneeded else ["src/mail/new.py"]}
        if i < unneeded:
            _add(body, "loaded_unneeded", path, "info", confidence="ai_review", detail="It is about mails.", data={"file": path, "scope": scope, "given_by": given_by})
        assert (await send(laptop, body, f"sess_{i}")).status_code == 200
    async with session_scope() as db:
        await group_repo(db, 1)
    return await _repo(ana)


async def test_a_file_that_is_loaded_without_need_is_listed(ana) -> None:
    repo = await _loads(ana, 5, 3)
    [issue] = repo["issues"]
    assert (issue["type"], issue["target"], issue["level"], issue["sessions"], issue["detail"]["loaded"]) == ("loaded_unneeded", MAIL, "habit", 3, 5)
    [file] = repo["guidance"]["files"]
    assert (file["loaded"], file["unneeded"]) == (5, 3)
    first = (await ana.web.get("/api/sessions")).json()["sessions"][-1]
    [had] = (await ana.web.get(f"/api/sessions/{first['id']}")).json()["guidance"]
    assert had["unneeded"] is True


async def test_a_file_that_most_sessions_need_is_not_listed(ana) -> None:
    assert (await _loads(ana, 7, 3))["issues"] == []


async def test_older_reviews_that_were_not_asked_do_not_count_as_needed(ana) -> None:
    assert (await _loads(ana, 7, 3, prompts=9))["issues"][0]["sessions"] == 3


async def test_a_personal_file_is_not_the_repositorys_business(ana) -> None:
    assert (await _loads(ana, 4, 4, scope="global"))["issues"] == []


async def _fix(ana) -> dict:
    [issue] = (await _repo(ana))["issues"]
    return (await ana.web.get(f"/api/issues/{issue['id']}")).json()["fix"]


async def test_it_gets_a_header_that_loads_it_for_its_files(ana, ai) -> None:
    await _loads(ana, 5, 3)
    ai.reply = {"mode": "files", "patterns": ["src/mail/**"], "why": "Only mails need it."}
    assert await fixes.suggest_fix(1) == "created"
    assert "- Goal 0 [web/a.css]" in ai.prompts[0] and "- Goal 4 [src/mail/new.py]" in ai.prompts[0].split("Sessions that needed it")[1]
    fix = await _fix(ana)
    assert '+inclusion: "fileMatch"' in fix["diff"] and '+fileMatchPattern: "src/mail/**"' in fix["diff"] and "-inclusion: always" in fix["diff"]
    assert (fix["kind"], fix["editable"], fix["by_ai"], fix["text"]) == ("load_less", False, True, 'inclusion: "fileMatch"\nfileMatchPattern: "src/mail/**"')
    assert await fixes.suggest_fix(1) == "unchanged"


@pytest.mark.parametrize(("patterns", "why"), [
    (["**/*"], "not all"), ([], "not all"), (["web/**"], "did not need"), (["docs/**"], "miss the files"),
])
async def test_patterns_that_do_not_fit_the_sessions_are_refused(ana, ai, patterns, why) -> None:
    await _loads(ana, 5, 3)
    ai.reply = {"mode": "files", "patterns": patterns, "why": "x"}
    assert await fixes.suggest_fix(1) == "none" and why in ai.prompts[1]
    assert "inclusion: auto" in (await _fix(ana))["why"]


async def test_a_pattern_that_nothing_speaks_for_is_refused(ana, ai) -> None:
    await _loads(ana, 3, 3)
    ai.reply = {"mode": "files", "patterns": ["invented/**"], "why": "x"}
    assert await fixes.suggest_fix(1) == "none" and "nothing that the file is about" in ai.prompts[1]


async def test_a_description_is_the_other_way(ana, ai) -> None:
    await _loads(ana, 4, 4)
    ai.reply = {"mode": "description", "description": "Mail templates and their footer. Use when a mail is written or changed.", "why": "x"}
    assert await fixes.suggest_fix(1) == "created"
    assert '+inclusion: "auto"' in (await _fix(ana))["diff"]


async def test_a_skill_gets_a_closer_description_and_never_a_pattern(ana, ai) -> None:
    path = ".kiro/skills/mail/SKILL.md"
    now = "Mail templates, their footer and any other work"
    await _loads(ana, 4, 4, path, raw=f"---\nname: mail\ndescription: {now}\n---\n{TEXT}")
    ai.reply = {"mode": "files", "patterns": ["src/mail/**"], "why": "x"}
    assert await fixes.suggest_fix(1) == "none" and '"mode": "files"' not in ai.prompts[0] and "unknown value" in ai.prompts[1]
    ai.reply = {"mode": "description", "description": now, "why": "x"}
    assert await fixes.suggest_fix(1, force=True) == "none" and "has now" in ai.prompts[-1]
    ai.reply |= {"description": "Mail templates with subject and footer. Use only when a mail template is changed."}
    assert await fixes.suggest_fix(1, force=True) == "created" and "+description:" in (await _fix(ana))["diff"]


@pytest.mark.parametrize(("path", "given_by", "says"), [(MAIL, "payments", "under `resources`"), ("AGENTS.md", "", "always loaded in full")])
async def test_what_no_header_can_change_is_explained(ana, ai, path, given_by, says) -> None:
    await _loads(ana, 3, 3, path, raw=TEXT if path == "AGENTS.md" else RAW, given_by=given_by)
    assert await fixes.suggest_fix(1) == "none" and ai.prompts == []
    assert says in (await _fix(ana))["why"]


async def test_the_change_can_be_opened_as_a_pull_request(ana, ai, github) -> None:
    github.files["main"] = RAW
    await _loads(ana, 5, 3)
    ai.reply = {"mode": "files", "patterns": ["src/mail/**"], "why": "Only mails need it."}
    await fixes.suggest_fix(1)
    [issue] = (await _repo(ana))["issues"]
    res = await ana.web.post(f"/api/issues/{issue['id']}/pull", json={"fix": (await _fix(ana))["id"]})
    assert res.status_code == 200, res.text
    changed = github.files[github.pulls[0]["head"]]
    after = read_file(changed, kind="steering", path=MAIL)
    assert (after["loads"], after["patterns"], after["problem"]) == ("on_match", ["src/mail/**"], "") and changed.endswith(TEXT)
