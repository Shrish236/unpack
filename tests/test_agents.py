"""Custom agents: what their own file lists reaches them, and the log doesn't say so."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cli.runner import merge_snapshots
from tests.kiro_log import SKILL as ADD_DISCOUNT
from tests.kiro_log import SNAPSHOT, Log
from unpack_core.ai.turns import describe
from unpack_core.checks import run_checks
from unpack_core.checks.skills import skill_use
from unpack_core.guidance import for_agents
from unpack_core.shell import as_run, read_shell, without_cd
from unpack_core.snapshot import capture_workspace_snapshot
from unpack_core.timeline import Timeline
from unpack_core.workspace import Workspace

HEAD = "---\nname: {}\ndescription: Use for {}.\n---\nDo it.\n"


@pytest.fixture
def snap(tmp_path: Path) -> dict:
    agent = {"name": "helper", "resources": [
        "file://docs/guide.md", "file://.kiro/steering/listed/*.md", "file://.kiro/skills/full/SKILL.md", "skill://extra/**/SKILL.md", "skill://.kiro/skills/a/deep/SKILL.md",
        {"type": "knowledgeBase", "source": "file://x"}]}
    for path, text in {
        ".kiro/agents/other-name.json": json.dumps(agent), ".kiro/agents/bare.json": '{"name": "bare"}', ".kiro/agents/broken.json": "{",
        ".kiro/steering/always.md": "Be brief.\n", ".kiro/steering/listed/manual.md": "---\ninclusion: manual\n---\nNever call `round()`.\n",
        ".kiro/skills/full/SKILL.md": "No header at all.\n", ".kiro/skills/a/deep/SKILL.md": HEAD.format("deep", "deep work"),
        "extra/far/SKILL.md": HEAD.format("far", "tax"), "extra/node_modules/x/SKILL.md": HEAD.format("x", "x"), "docs/guide.md": "Read me.\n", "docs/other.md": "Not listed.\n",
    }.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
    return capture_workspace_snapshot(tmp_path, kiro_dir=tmp_path / "home/.kiro")


def _by_path(snapshot: dict) -> dict[str, tuple[str, bool]]:
    return {i["path"]: (i["loads"], bool(i.get("given_by"))) for i in [*snapshot["steering"], *snapshot["skills"]]}


def _session(snapshot: dict, *agents: str) -> tuple[Timeline, Workspace]:
    log = Log().user("Do deep work with far").steering(".kiro/steering/always.md").edit("a.py", "1", "round(2)").say("Done.").end()
    log.meta["agentMode"] = agents[-1]
    had = for_agents(snapshot, list(agents)) | {"agents_seen": list(agents)}
    return log.timeline(guidance=had), Workspace.from_snapshot(had)


def test_what_the_agents_file_lists_reaches_that_agent_alone(snap) -> None:
    usual, custom = _by_path(for_agents(snap, ["vibe"])), _by_path(for_agents(snap, ["helper"]))
    assert usual == _by_path(for_agents(snap, ["bare"])), "an agent that lists nothing has Kiro's usual guidance"
    assert "docs/guide.md" not in usual and "extra/far/SKILL.md" not in usual
    assert usual[".kiro/skills/full/SKILL.md"] == ("on_request", False) and usual[".kiro/steering/always.md"] == custom[".kiro/steering/always.md"] == ("always", False)
    assert {p for p, (_, given) in custom.items() if given} == {"docs/guide.md", ".kiro/steering/listed/manual.md", ".kiro/skills/full/SKILL.md"}
    # `skill://` gives the agent only the name and the description.
    assert custom[".kiro/skills/a/deep/SKILL.md"] == custom["extra/far/SKILL.md"] == ("on_description", False)
    assert "docs/other.md" not in custom and "extra/node_modules/x/SKILL.md" not in custom


def test_a_file_that_the_agent_was_given_is_not_called_unused(snap) -> None:
    tl, ws = _session(snap, "helper")
    states = {s["path"]: s["state"] for s in skill_use(tl, ws)}
    assert states[".kiro/skills/full/SKILL.md"] == "given" and states["extra/far/SKILL.md"] == "not_loaded"
    findings, errors = run_checks(tl, ws)
    assert not errors and not [f for f in findings if "full" in f.target or f.type in ("guidance_not_given", "skill_partly_followed")]
    [broken] = [f for f in findings if f.type == "rule_broken"]
    assert broken.data["loaded"] == "loaded" and tl.agents == ["helper"]


def test_after_a_switch_nobody_says_from_when_on_a_file_was_known(snap) -> None:
    tl, ws = _session(snap, "vibe", "helper")
    [broken] = [f for f in run_checks(tl, ws)[0] if f.type == "rule_broken"]
    assert broken.data["loaded"] == "unknown" and tl.agents == ["vibe", "helper"]


def test_nothing_is_said_about_loading_when_the_agents_file_is_not_known() -> None:
    log = Log().user("Add a discount now").steering("other.md").edit("a.py", "1", "2").say("Done.").end()
    kinds = {}
    for agent in ("vibe", "gone"):
        log.meta["agentMode"] = agent
        kinds[agent] = {f.type for f in run_checks(log.timeline(), Workspace.from_snapshot(SNAPSHOT))[0]}
    assert "skill_not_loaded" in kinds["vibe"] and "skill_not_loaded" not in kinds["gone"] and ADD_DISCOUNT["name"] == "add-discount"


def test_an_agent_that_was_seen_once_stays_known(snap) -> None:
    later = merge_snapshots(snap | {"agents_seen": ["helper"]}, snap | {"agents": {}, "agent_docs": []})
    assert later["agents_seen"] == ["helper"] and "helper" in later["agents"] and [i["path"] for i in later["agent_docs"]]


@pytest.mark.parametrize("command", ["make run < /dev/null", "cat /dev/null", "ls > /dev/null 2>&1", "ls 2>/dev/null", "echo x | tee /dev/null", "cp /dev/null /dev/stdout"])
def test_dev_null_is_not_a_file(command) -> None:
    facts = read_shell(command, root="/w")
    assert facts.reads == facts.writes == facts.deletes == []
    log = Log().user("Go")
    for _ in range(4):
        log.sh(command, "x")
    assert not [f for f in run_checks(log.end().timeline(), Workspace())[0] if f.type == "repeated_read"]


def test_the_folder_never_hides_the_command() -> None:
    assert without_cd('cd "/a b/c" && cd d; npm test') == ("/a b/c/d", "npm test")
    assert without_cd("cd /a") == ("", "cd /a") and without_cd("cdk deploy && ls") == ("", "cdk deploy && ls")
    assert as_run("cd /a/b && make test 2>&1 | tail") == "make test 2>&1 | tail  [in /a/b]"
    where = "/very/long/" + "folder/" * 60
    log = Log().user("Go")
    for _ in range(3):
        log.sh(f"cd {where} && ./deploy.sh --stage", "Error: no key", 1)
    tl = log.end().timeline()
    [f] = [f for f in run_checks(tl, Workspace())[0] if f.type == "repeated_failure"]
    assert f.detail.startswith("`./deploy.sh --stage` gave")
    assert "./deploy.sh --stage" in describe(next(e for e in tl.events if e.kind == "shell"), 700)


def test_ai_sees_whole_commands_what_was_replaced_and_what_a_tool_was_asked() -> None:
    long = "cd app && python tool.py " + " ".join(f"--option-{i}=value" for i in range(60))
    tl = Log().user("Go").sh(long, "ok").edit("a.py", "OLD_TEXT", "NEW_TEXT").tool("mcp_db_query", {"sql": "select secret_column"}).end().timeline()
    text = "\n".join(describe(e, 6000, 1500, 1500) for e in tl.events)
    assert "--option-30=" in text and "OLD_TEXT" in text and "NEW_TEXT" in text and "select secret_column" in text and "characters cut" not in text
