"""How steering and skill files load. The expected values were measured with Kiro CLI 3.13."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from cli import main
from cli.runner import merge_snapshots
from tests.kiro_log import ROOT, STEERING, Log
from unpack_core.checks import run_checks
from unpack_core.checks.skills import skill_use
from unpack_core.guidance import covers, explain, read_file, set_header, top_folder_only
from unpack_core.snapshot import capture_workspace_snapshot
from unpack_core.workspace import Workspace

ABOUT = "description: Use for bananas."


def _write(root: Path, files: dict[str, str]) -> dict[str, Any]:
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
    return capture_workspace_snapshot(root, kiro_dir=root / "home/.kiro")


@pytest.mark.parametrize(("header", "loads", "problem"), [
    (f"---\nname: k\n{ABOUT}\n---\n", "on_description", ""),
    (f"---\r\nname: k\r\n{ABOUT}\r\n---\r\n", "on_description", ""),
    (f"\ufeff---\nname: k\n{ABOUT}\n---\n", "on_description", ""),
    ("---\nname: k\ndescription: >\n  Use for\n  figs.\n---\n", "on_description", ""),
    ("---\nname: k\ndescription:\n  Use for figs.\n---\n", "on_description", ""),
    ("---\nname: k\ndescription: Fruit helper: use for figs\n---\n", "on_description", ""),
    (f"---\nname: another-name\n{ABOUT}\n---\n", "on_description", ""),
    (f"---\nname: k\ndescription: {'a' * 1024}\n---\n", "on_description", ""),
    (f"---\nname: k\ndescription: {'a' * 1025}\n---\n", "never", "long_description"),
    ("---\nname: k\n---\n", "never", "no_description"),
    ("---\nname: k\ndescription:\n---\n", "never", "no_description"),
    ("---\nname: k\ndescription: [a, b]\n---\n", "never", "no_description"),
    (f"---\n{ABOUT}\n---\n", "never", "no_name"),
    ("", "never", "no_header"),
    (f"\n---\nname: k\n{ABOUT}\n---\n", "never", "header_not_first"),
    (f"---\nname: k\n{ABOUT}\n", "never", "header_not_closed"),
    (f"---\nname: k\n\t{ABOUT}\n---\n", "never", "header_broken"),
    *((f"---\nname: {n}\n{ABOUT}\n---\n", "never", "bad_name") for n in ("Upper", "a_b", "a b", "-a-", "a--b", "123", "a.b", "n" * 65)),
])
def test_skills(header, loads, problem) -> None:
    got = read_file(header + "Do it.\n", kind="skill", path=".kiro/skills/k/SKILL.md")
    assert (got["loads"], got["problem"]) == (loads, problem)
    assert bool(explain(got)) == bool(problem) and "{x}" not in explain(got)


@pytest.mark.parametrize(("header", "loads", "problem"), [
    ("", "always", ""), ("---\ninclusion: always\n---\n", "always", ""), ("---\ninclusion: Always\n---\n", "always", ""),
    ("---\ninclusion:\n---\n", "always", ""), ("---\ninclusion: always\n", "always", ""),
    ("---\ninclusion: \"manual\" # note\n---\n", "on_request", ""),
    ("---\ninclusion: fileMatch\nfileMatchPattern: \"**/*.py\"\n---\n", "on_match", ""),
    ("---\ninclusion: fileMatch\nfileMatchPattern: [\"a/*.py\", \"b/*.py\"]\n---\n", "on_match", ""),
    ("---\ninclusion: fileMatch\nfileMatchPattern: []\n---\n", "never", "no_pattern"),
    ("---\ninclusion: fileMatch\nfileMatchPattern: **/*.py\n---\n", "always", "header_broken"),
    (f"---\ninclusion: auto\nname: Any Name\n{ABOUT}\n---\n", "on_description", ""),
    (f"---\ninclusion: auto\n{ABOUT}\n---\n", "on_description", ""),
    ("---\ninclusion: auto\nname: k\n---\n", "never", "no_description"),
    ("---\ninclusion: auto\nname: k\ndescription: Mail rules: use for mail\n---\n", "always", "header_broken"),
    ("\n---\ninclusion: manual\n---\n", "always", "header_not_first"), ("---\ninclusion: filematch\n---\n", "always", "unknown_mode"),
    (f"---\nname: k\n{ABOUT}\n---\n", "always", "no_mode"),
])
def test_steering(header, loads, problem) -> None:
    got = read_file(header + "Do it.\n", kind="steering", path=".kiro/steering/k.md")
    assert (got["loads"], got["problem"]) == (loads, problem)


def test_a_rule_with_a_line_across_the_page_is_no_header() -> None:
    got = read_file("# Title\n\n---\n\nText\n\n---\nMore\n", kind="steering", path=".kiro/steering/k.md")
    assert (got["loads"], got["problem"], got["first_line"]) == ("always", "", 1)


def test_places_and_same_names(tmp_path) -> None:
    head = "---\nname: {}\ndescription: x y\n---\n"
    snap = _write(tmp_path, {
        ".kiro/skills/group/deep/SKILL.md": head.format("deep"), ".kiro/skills/a/SKILL.md": head.format("same"), ".kiro/skills/b/SKILL.md": head.format("same"),
        ".agents/skills/c/SKILL.md": head.format("c"), ".agents/skills/b/SKILL.md": head.format("same"), "home/.kiro/skills/c/SKILL.md": head.format("c"),
        ".kiro/skills/d/SKILL.md": head.format("d"), ".kiro/steering/d.md": "---\ninclusion: auto\nname: d\ndescription: x\n---\n", "AGENTS.md": "Hi",
    })
    got = {i["path"]: (i["loads"], i["problem"]) for i in snap["steering"] + snap["skills"]}
    assert got[".kiro/skills/group/deep/SKILL.md"] == ("never", "wrong_place")
    hidden = {p for p, g in got.items() if g[1] == "same_name"}
    assert hidden == {".kiro/skills/a/SKILL.md", ".agents/skills/b/SKILL.md", "~/.kiro/skills/c/SKILL.md", ".kiro/skills/d/SKILL.md"}
    assert got["AGENTS.md"] == ("always", "")


def test_a_nested_skill_may_reach_the_agent_in_another_way(tmp_path) -> None:
    head = "---\nname: {}\ndescription: x y\n---\n"
    files = {
        ".kiro/skills/top/SKILL.md": head.format("top") + "For refunds read refunds/SKILL.md.\n", ".kiro/skills/top/refunds/SKILL.md": head.format("refunds"),
        ".kiro/skills/top/lost/SKILL.md": head.format("lost"), ".kiro/skills/group/deep/SKILL.md": head.format("deep"),
        ".kiro/skills/group/bare/SKILL.md": "No header.\n", ".kiro/skills/x/node_modules/y/SKILL.md": head.format("y"), "shared/linked/SKILL.md": head.format("linked"),
    }
    (tmp_path / ".kiro/skills").mkdir(parents=True)
    (tmp_path / ".kiro/skills/linked").symlink_to(tmp_path / "shared/linked")

    def _got(more: dict[str, str]) -> dict[str, tuple[str, str]]:
        return {i["path"].removeprefix(".kiro/skills/"): (i["loads"], i["problem"]) for i in _write(tmp_path, files | more)["skills"]}

    alone = {"top/SKILL.md": ("on_description", ""), "linked/SKILL.md": ("on_description", ""), "top/refunds/SKILL.md": ("on_request", "part_of_skill"),
             "top/lost/SKILL.md": ("never", "not_mentioned"), "group/deep/SKILL.md": ("never", "wrong_place"), "group/bare/SKILL.md": ("never", "wrong_place")}
    assert _got({}) == alone
    # `*` is one folder, so this agent doesn't get the nested ones either.
    assert _got({".kiro/agents/a.json": '{"resources": ["skill://.kiro/skills/*/SKILL.md", {"type": "x"}]}', ".kiro/agents/broken.json": "{"}) == alone
    for where, agent in (
        (".kiro/agents/a.json", '{"resources": ["file://README.md", "skill://.kiro/skills/**/SKILL.md"]}'),
        (".kiro/agents/a.json", json.dumps({"resources": [f"skill://{tmp_path}/.kiro/skills/**/SKILL.md"]})),
        ("home/.kiro/agents/a.md", "---\nname: a\nresources:\n  - skill://./.kiro/skills/group/*/SKILL.md\n---\nHelp.\n"),
    ):
        (tmp_path / ".kiro/agents/a.json").unlink(missing_ok=True)
        got = _got({where: agent})
        assert got["group/deep/SKILL.md"] == ("on_request", "agent_only") and got["group/bare/SKILL.md"] == ("never", "wrong_place"), where


def test_what_an_older_version_said_about_a_nested_skill_is_looked_at_again() -> None:
    old = {"path": ".kiro/skills/g/deep/SKILL.md", "content_hash": "1", "loads": "never", "problem": "wrong_place"}
    now = old | {"loads": "on_request", "problem": "agent_only"}
    assert merge_snapshots({"skills": [old]}, {"skills": [now]})["skills"] == [now]
    assert merge_snapshots({"skills": [old]}, {"skills": [now | {"content_hash": "2"}]})["skills"] == [old], "another text is another file"


def test_only_a_skill_that_nothing_leads_to_is_reported() -> None:
    skill = {"path": ".kiro/skills/g/deep/SKILL.md", "kind": "skill", "scope": "workspace", "name": "deep", "description": "deep work", "text": "", "loads": "never", "problem": "wrong_place"}
    log = Log().user("Do the deep work").edit("a.py", "1", "2")
    assert _found(log, skill) == [("guidance_never_loads", skill["path"])]
    assert _found(Log().user("x").read(skill["path"]), skill) == [], "the agent read it, so it did get it"
    assert _found(log, skill | {"loads": "on_request", "problem": "agent_only", "problem_detail": "`a`"}) == []


def test_patterns() -> None:
    deep = "src/deep/app.py"
    yes = ["src/**", "**/*.{py,ts}", "**/app.py", "src/**/*.py", "src/*/*.py", "**/a??.py", "**/[ab]pp.py", "src/deep/**/app.py", "**"]
    no = ["*.py", "src/*.py", "/src/**/*.py", "./src/**/*.py", "src/", "src", "app.py", "**/*.PY", "**/*.py,**/*.ts", "*"]
    assert all(covers([p], deep) for p in yes) and not any(covers([p], deep) for p in no)
    assert covers(["*.py"], "top.py") and covers(["!**/*.ts"], deep) is None and covers([], deep) is None
    assert top_folder_only(["*.py"], deep) and not top_folder_only(["*.py"], "top.py") and not top_folder_only(["*.ts"], deep)
    assert covers(["**/" * 40 + "*.py"], "a/" * 200 + "x") is not True  # ends quickly


@pytest.mark.parametrize(("raw", "key", "value"), [
    ("---\ninclusion: auto\nname: k\ndescription: Mail: use it\n---\nT\n", "description", "Mail: use it"),
    ("\n\n---\nname: k\ndescription: x y\n---\nT\n", "name", "k"),
    ("---\nname: k\ndescription: >\n  old\n  text\nlicense: MIT\n---\nT\n", "description", 'A "new" one: yes'),
    ("T\n", "description", "New"),
])
def test_set_header(raw, key, value) -> None:
    new = set_header(raw, key, value)
    got = read_file(new, kind="steering", path=".kiro/steering/k.md")
    assert got[key] == value and got["text"] == "T\n" and got["problem"] in ("", "no_mode") and "old" not in new
    assert ("MIT" in new) == ("MIT" in raw)


# in a session

def _item(path: str, header: str) -> dict[str, Any]:
    kind = "skill" if path.endswith("SKILL.md") else "steering"
    return {"path": path, "kind": kind, "scope": "workspace", "content_hash": "h"} | read_file(header + "Text\n", kind=kind, path=path)


AUTO = _item(".kiro/steering/moves.md", "---\ninclusion: auto\nname: database-moves\ndescription: Database migration rules\n---\n")
PY = _item(".kiro/steering/py.md", "---\ninclusion: fileMatch\nfileMatchPattern: \"**/*.py\"\n---\n")
TOP = _item(".kiro/steering/top.md", "---\ninclusion: fileMatch\nfileMatchPattern: \"*.py\"\n---\n")
RULES = _item(STEERING["path"], "")


def _found(log: Log, *items: dict[str, Any]) -> list[tuple[str, str]]:
    findings, errors = run_checks(log.end().timeline(), Workspace(guidance=list(items)))
    assert not errors
    return [(f.type, f.target) for f in findings if f.check.startswith("guidance") or f.type == "skill_not_loaded"]


def test_steering_loaded_by_its_description_is_seen() -> None:
    uri = {"_meta": {"kiro": {"disclosedContext": {"type": "steering", "uri": f"file://{ROOT}/{AUTO['path']}"}}}}
    log = Log().user("Write database moves").tool("load_resource", {"id": "steering::database-moves"}, "Text", **uri).edit("a.sql", "a", "b")
    assert skill_use(log.end().timeline(), Workspace(guidance=[AUTO]))[0]["state"] == "loaded"
    assert _found(Log().user("Write database moves").edit("a.sql", "a", "b"), AUTO) == [("skill_not_loaded", "database-moves")]
    assert not _found(Log().user("Fix the login page").edit("a.py", "a", "b"), AUTO)


def test_file_patterns_against_the_log() -> None:
    assert _found(Log().user("x").steering().read("src/a.py"), RULES, PY) == [("guidance_not_given", PY["path"])]
    assert not _found(Log().user("x").steering().read("src/a.py").steering(PY["path"]), RULES, PY)
    assert not _found(Log().user("x").steering().sh("cat src/a.py", "x"), RULES, PY)  # the shell does not trigger patterns
    assert not _found(Log().user("x").steering().read("src/a.ts"), RULES, PY)
    assert _found(Log().user("x").steering().read("src/a.py"), RULES, TOP) == [("guidance_pattern_too_narrow", TOP["path"])]
    assert not _found(Log().user("x").read("src/a.py"), PY)  # a log that records no loading proves nothing


def test_always_file_that_was_not_given() -> None:
    other = _item(".kiro/steering/other.md", "")
    assert _found(Log().user("x").steering(), RULES, other) == [("guidance_not_given", other["path"])]
    assert not _found(Log().user("x").steering(), RULES, other | {"came_later": True})
    assert not _found(Log().user("x").steering(), RULES, other | {"scope": "global"})


def test_setup_problems_and_failed_loads() -> None:
    broken = _item(".kiro/skills/k/SKILL.md", "---\nname: k\n---\n")
    wrong = _item(".kiro/steering/w.md", "---\ninclusion: auto\ndescription: a: b\n---\n")
    assert _found(Log().user("x"), broken, wrong) == [("guidance_never_loads", broken["path"]), ("guidance_wrong_mode", wrong["path"])]
    (f, *_), _ = run_checks(Log().user("x").end().timeline(), Workspace(guidance=[broken | {"scope": "global"}]))
    assert f.severity == "info" and "no description" in f.detail
    log = Log().user("x").tool("load_resource", {"id": "skill::k"}, "Use one exact resource ID", False)
    assert ("guidance_load_failed", "k") in _found(log, broken)


def test_check_command(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    _write(tmp_path / "r", {".kiro/skills/k/SKILL.md": "---\nname: k\n---\n", ".kiro/steering/a.md": "Hi"})
    assert main.main(["check", str(tmp_path / "r")]) == 1
    out = capsys.readouterr().out
    assert "✓ .kiro/steering/a.md\n    loads every time" in out and "✗ .kiro/skills/k/SKILL.md\n    NEVER loads: it has no description" in out
    assert "2 steering and skill files, 1 with a problem." in out


def test_summary_is_told_what_was_loaded_and_read() -> None:
    from unpack_core.ai.summary import evidence

    uri = {"_meta": {"kiro": {"disclosedContext": {"type": "steering", "uri": f"file://{ROOT}/{AUTO['path']}"}}}}
    log = Log().user("What are the rules?").tool("load_resource", {"id": "steering::database-moves"}, "Text", **uri).read("src/a.py").say("Two.").end()
    text = evidence(log.timeline(), [], [])
    assert "SKILL" in text and "READ src/a.py -> ok" in text and AUTO["path"] in text


@pytest.mark.parametrize(("text", "kind", "value"), [
    ("Never call pytest directly, also when checking a single test: `make test` sets it up.", "ban_command", "pytest"),
    ("Never run pytest directly. Run `make test`.", "ban_command", "pytest"),
    ("Never run `pytest`, even if it is faster.", "ban_command", "pytest"),
    ("Never run pytest when the database is down.", "other", ""), ("Never run `pytest` unless asked.", "other", ""),
])
def test_what_a_rule_forbids_survives_rewording(text, kind, value) -> None:
    from unpack_core.rules import split_rules

    rule = split_rules({"path": "a", "text": f"- {text}\n"})[0]
    assert (rule.kind, rule.value) == (kind, value)
