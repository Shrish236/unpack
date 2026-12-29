"""Skills that the agent could have loaded and didn't: what code asks about, and what Tier 2 is asked."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.kiro_log import Log
from unpack_core.ai import unused
from unpack_core.ai.review import review_finding
from unpack_core.ai.summary import ai_summary, code_summary
from unpack_core.checks import run_checks
from unpack_core.checks.skills import commands_of
from unpack_core.schema import Finding, found_by
from unpack_core.workspace import Workspace


def _skill(name: str, description: str, text: str = "Take care.\n") -> dict[str, Any]:
    return {"path": f".kiro/skills/{name}/SKILL.md", "kind": "skill", "scope": "workspace", "content_hash": "c", "name": name, "description": description,
            "text": text, "loads": "on_description", "first_line": 5}


MOVES = _skill("database-migrations", "Write and run a database migration with alembic. Use when a table or column changes.",
               "1. Run `alembic revision --autogenerate -m \"text\"`.\n2. Run `make test`.\n\n```bash\n$ alembic upgrade head\ngit status\n```\n")
DEPLOY = _skill("deploy-staging", "Deploy the service to the staging cluster.", "Run `kubectl apply -f k8s/`, then `kubectl rollout status`.")
REVIEW = _skill("pr-review", "Review a pull request against our standards.")


def _found(log: Log, *skills: dict[str, Any]) -> list[Finding]:
    findings, errors = run_checks(log.say("Done.").end().timeline(), Workspace(guidance=list(skills)))
    assert not errors
    return [f for f in findings if f.type == "skill_not_loaded"]


# the fixed check
def test_the_description_counts_and_not_only_the_name() -> None:
    (f,) = _found(Log().user("Add a discount_code column to the orders table").edit("a.py", "a", "b"), MOVES, DEPLOY)
    assert (f.target, f.severity, f.data["match"], f.data["shared_words"]) == ("database-migrations", "question", "description", ["column", "table"])


@pytest.mark.parametrize("log", [
    Log().user("Deploy this to staging").sh("helm upgrade shop ./chart", "ok"),  # no file changed
    Log().user("Plan the deploy to staging").say("Shall I?").end().user("yes").edit("k8s/a.yaml", "a", "b"),  # done one turn later
])
def test_the_work_need_not_be_a_changed_file_in_the_same_turn(log: Log) -> None:
    (f,) = _found(log, MOVES, DEPLOY)
    assert (f.target, f.data["match"]) == ("deploy-staging", "name")


def test_work_done_by_hand_with_the_commands_of_a_skill() -> None:
    log = Log().user("Ship it").sh("kubectl apply -f k8s/staging.yaml", "ok").sh("kubectl rollout status deploy/shop", "ok")
    (f,) = _found(log, MOVES, DEPLOY)
    assert f.data["commands"] == ["kubectl apply", "kubectl rollout status"] and len(f.steps) == 3 and f.title.startswith("The agent ran `kubectl apply`")
    # The same commands stand in the rules too, so the agent may know them from there.
    rules = {"path": "AGENTS.md", "kind": "repo_doc", "name": "AGENTS.md", "loads": "always", "text": "`kubectl apply` and `kubectl rollout status`"}
    log = Log().user("Ship it").sh("kubectl apply -f k8s/staging.yaml", "ok").sh("kubectl rollout status deploy/shop", "ok")
    assert not _found(log, DEPLOY, rules)


def test_commands_of_a_skill_leave_out_everyday_ones_and_what_differs_from_run_to_run() -> None:
    assert commands_of(MOVES) == ["alembic revision", "make test", "alembic upgrade head"]


@pytest.mark.parametrize("log", [
    Log().user("Make the button on the login page blue").edit("web/a.css", "red", "blue").sh("npm run build", "ok"),
    Log().user("What does the staging deploy do?").sh("grep -r deploy .", "ok"),  # a question wants no steps
    Log().user("Review my wording").sh("cat a.md", "text"),  # one common word of a name
    Log().user("Tidy up").sh("git status", "clean").sh("make test", "3 passed"),
    Log().user("Deploy this to staging"),  # nothing was done
])
def test_other_work_is_not_held_against_a_skill(log: Log) -> None:
    assert _found(log, MOVES, DEPLOY, REVIEW) == []


def test_a_loaded_skill_is_not_asked_about() -> None:
    assert not _found(Log().user("Deploy this to staging").tool("load_resource", {"id": "skill::deploy-staging"}, "...").sh("kubectl apply -f a", "ok"), DEPLOY)


# Tier 2
def _tl():
    return Log().user("Ship it").sh("helm upgrade shop ./chart", "ok").say("Shipped.").end().timeline()


def _answer(**more: Any) -> str:
    return json.dumps({"goal": "Ship", "summary": "It was shipped.", "match": "done", "started_by": "person"} | more)


def test_tier_2_is_given_every_skill_that_was_not_loaded() -> None:
    tl, ws, asked = _tl(), Workspace(guidance=[MOVES, DEPLOY]), []
    assert not [f for f in run_checks(tl, ws)[0] if f.type == "skill_not_loaded"], "words alone can't tell"
    run = next(e.step for e in tl.events if e.kind == "shell")

    def _ask(prompt: str) -> str:
        asked.append(prompt)
        return _answer(unused_skills=[{"skill": "S2", "why": "S2 covers the deployment.", "events": [f"E{run}"]}, {"skill": "S1", "why": "x", "events": [999]},
                                      {"skill": "S1", "why": "x", "events": [1]}, {"skill": "S9", "why": "x", "events": [run]}, {"skill": "S1", "events": 5}, "S1"])

    _, [f] = ai_summary(_ask, tl, [], code_summary(tl, []), skills=unused.candidates(tl, ws, [])) or (None, [])
    assert "S2 deploy-staging: Deploy the service to the staging cluster." in asked[0] and '"unused_skills": [' in asked[0]
    assert (f.type, f.target, f.steps, f.verdict, f.detail) == ("skill_not_loaded", "deploy-staging", [run], "not_reviewed", "The skill covers the deployment.")
    assert found_by(f.type, f.confidence, f.check) == "tier2"
    reviewed = []
    done = review_finding(lambda p: reviewed.append(p) or json.dumps({"verdict": "real_problem", "cause": "guidance_not_loaded", "why": "It deployed.", "events": [run]}), f, tl, ws)
    assert done.verdict == "real_problem" and "kubectl rollout status" in reviewed[0], "the review sees the text of the skill"


def test_tier_2_is_not_asked_without_a_skill_in_question() -> None:
    tl, asked = _tl(), []
    ai_summary(lambda p: asked.append(p) or _answer(), tl, [], code_summary(tl, []), skills=[])
    assert "unused_skills" not in asked[0] and "Skills that were not loaded" not in asked[0]
    known = Finding(type="skill_not_loaded", check="skill_not_loaded", check_version=3, title="x", data={"file": DEPLOY["path"]})
    assert unused.candidates(tl, Workspace(guidance=[DEPLOY]), [known]) == []
    assert unused.candidates(tl, Workspace(guidance=[DEPLOY | {"loads": "never"}, DEPLOY | {"not_opened": True}]), []) == []
    assert unused.candidates(Log().user("Hi").say("Hello.").end().timeline(), Workspace(guidance=[DEPLOY]), []) == []


@pytest.mark.parametrize(("verdict", "kept"), [("real_problem", 1), ("justified", 0)])
def test_the_laptop_shows_only_what_the_review_agrees_with(home, verdict: str, kept: int) -> None:
    """The whole way through the program."""
    from cli.runner import Runner
    from cli.store import Store
    from tests import replay

    mock = replay.load("clean-question")
    mock["files"] = mock["files"] | {".kiro/skills/deploy-staging/SKILL.md": "---\nname: deploy-staging\ndescription: Deploy the service.\n---\nRun it.\n"}
    log = Log("sess_ship").user("Ship it").sh("helm upgrade shop ./chart", "ok").say("Shipped.").end()
    repo = replay.make_repo(home / "shop", mock["files"])
    replay.write_session(home / "kiro", repo, {"session": log.meta, "messages": log.records})
    step = next(e.step for e in log.timeline().events if e.kind == "shell")

    def _ask(prompt: str) -> str:
        kind = replay.kind_of(prompt)
        if kind == "claims":
            return '{"claims": []}'
        if kind == "turns":
            return json.dumps({"notes": [{"turn": 1, "asked": "ship", "did": "shipped"}]})
        if kind == "review":
            return json.dumps({"verdict": verdict, "cause": "guidance_not_loaded", "why": "It deployed by itself.", "events": [step]})
        return _answer(unused_skills=[{"skill": "S1", "why": "It is a deployment.", "events": [step]}])

    import gzip

    store = Store()
    Runner(store, server="http://localhost:1", settings={}, ask=_ask).tick(budget_s=30)
    body = json.loads(gzip.decompress(store.rows("SELECT body FROM uploads")[0]["body"]))
    assert body["ai"] == "done" and len([f for f in body["findings"] if f["type"] == "skill_not_loaded"]) == kept
