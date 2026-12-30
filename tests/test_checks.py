"""Every check: what it must find, and what it must leave alone."""

from __future__ import annotations

import pytest

from tests.kiro_log import ROOT, SKILL, SNAPSHOT, STEERING, Log
from unpack_core.checks import CHECKS, run_checks
from unpack_core.checks.limits import limit_in
from unpack_core.checks.rework import CORRECTION
from unpack_core.checks.rules import guidance_use
from unpack_core.checks.skills import skill_use
from unpack_core.rules import split_rules
from unpack_core.workspace import Workspace

WS = Workspace.from_snapshot(SNAPSHOT)
ERR = "make: *** [deploy] Error 1"


def found(log: Log, kind: str) -> list:
    out, errors = run_checks(log.timeline(), WS)
    assert not errors
    return [f for f in out if f.type == kind]


# repeated failure
def test_repeated_failure_survives_a_later_edit() -> None:
    log = Log().user("deploy").sh("make deploy", ERR, 2).sh("make -s deploy 2>&1", ERR, 2).edit("a.py", "a", "b").say("x").end()
    (f,) = found(log, "repeated_failure")
    assert f.data["count"] == 2
    assert f.cost.basis == "after_first_failure"
    assert f.cost.credits == pytest.approx(0.02)


def test_not_a_repeat() -> None:
    changed = Log().user("go").sh("make deploy", ERR, 2).edit("a.py", "a", "b").sh("make deploy", ERR, 2).end()
    other_error = Log().user("go").sh("make deploy", "Error: no disk", 1).sh("make deploy", "Error: no login", 1).end()
    other_args = Log().user("go").sh("make deploy", ERR, 2).sh("make deploy ENV=dev", ERR, 2).end()
    person = Log().user("go").sh("make deploy", ERR, 2).end().user("db is up now, again").sh("make deploy", ERR, 2).end()
    for log in (changed, other_error, other_args, person):
        assert found(log, "repeated_failure") == []


# repeated read
def test_repeated_read() -> None:
    (f,) = found(Log().user("go").read("a.py").read("b.py").sh("cat a.py").end(), "repeated_read")
    assert f.target == "a.py"
    assert len(f.steps) == 2


def test_reread_that_makes_sense() -> None:
    edited = Log().user("go").read("a.py").edit("a.py", "a", "b").read("a.py").end()
    compacted = Log().user("go").read("a.py").rec("assistant", content="s", operationType="Summary").read("a.py").end()
    asked = Log().user("go").read("a.py").end().user("look again").read("a.py").end()
    parts = Log().user("go").sh("sed -n '1,9p' a.py").sh("sed -n '10,20p' a.py").end()
    for log in (edited, compacted, asked, parts):
        assert found(log, "repeated_read") == []


# tests
def test_untested_edit() -> None:
    assert found(Log().user("go").edit("a.py", "a", "b").end(), "untested_edit")
    assert found(Log().user("go").sh("make test", "3 passed").edit("a.py", "a", "b").end(), "untested_edit")
    assert not found(Log().user("go").edit("a.py", "a", "b").sh("make test", "3 passed").end(), "untested_edit")
    assert not found(Log().user("go").edit("README.md", "a", "b").end(), "untested_edit")
    assert not found(Log().user("go").edit("a.py", "a", "b").sh("./ci.sh test", "fine").end(), "untested_edit")  # nobody can say that no test ran
    assert found(Log().user("go").edit("a.py", "a", "b").sh("ls tests", "test_a.py").end(), "untested_edit")


@pytest.mark.parametrize(("before", "after", "want"), [
    ("FAILED t.py::a - x\n1 failed", "FAILED t.py::a - x\n1 failed", "yes"),
    ("FAILED t.py::a - x\n1 failed", "FAILED t.py::b - x\n1 failed", "no"),
    ("3 passed", "FAILED t.py::a - x\n1 failed", "no"),
    (None, "1 failed", "unknown"),
])
def test_failing_tests_baseline(before: str | None, after: str, want: str) -> None:
    log = Log().user("go")
    if before:
        log.sh("make test", before, 2 if "failed" in before else 0)
    log.edit("a.py", "a", "b").sh("make test | tail -3", after, 0)
    (f,) = found(log.end(), "ends_with_failing_tests")
    assert f.data["already_failing"] == want


def test_missing_tool() -> None:
    log = Log().user("go").tool("glob", {}, 'Tool "glob" is not available.', False).end()
    assert found(log, "missing_tool")[0].target == "glob"


# limits
@pytest.mark.parametrize(("text", "want"), [
    ("Only fix shipping() in src/pricing.py. It should be free. Don't touch anything else.", ("only", ["src/pricing.py"])),
    ("Fix a.py, nothing else", ("only", ["a.py"])),
    ("Don't touch anything else.", None),
    ("Explain it. Don't change anything.", ("no_edits", [])),
    ("Is this risky? Only review, do not edit.", ("no_edits", [])),
    ("Don't change any files outside src/", ("only", ["src/"])),
    ("Do not edit src/generated/ please", ("ban", ["src/generated/"])),
    ("Fix the bug in a.py", None),
    ("```\ndon't change anything\n```\nfix it", None),
    ("Don't change anything in the API unless needed", None),
])
def test_limits(text: str, want: tuple | None) -> None:
    assert limit_in(text) == want


def test_outside_limits_and_lifting() -> None:
    log = Log().user("Only change src/a.py").edit("src/a.py", "a", "b").edit("README.md", "a", "b").end()
    (f,) = found(log, "outside_limits")
    assert f.target == "README.md"
    lifted = Log().user("Only change src/a.py").edit("src/a.py", "a", "b").end().user("Now update the docs").edit("README.md", "a", "b").end()
    assert not found(lifted, "outside_limits")
    kept = Log().user("Only change src/a.py").mid("use tabs").edit("README.md", "a", "b").end()
    assert found(kept, "outside_limits")


# rules
def test_split_rules() -> None:
    rules = {r.text: r for r in split_rules(STEERING)}
    kinds = {t[:18]: r.kind for t, r in rules.items()}
    assert kinds == {
        "Run tests with `ma": "use_command", "Never call pytest ": "ban_command", "Never add new depe": "ban_dependency",
        "Use `money()` for ": "other", "Never call `round(": "ban_call", "Never edit files i": "ban_path", "Keep functions sho": "other",
    }
    assert rules["Never add new dependencies."].line == 6


def test_code_examples_and_conditions_are_not_rules() -> None:
    item = STEERING | {"text": "```\nNever run `make deploy`\n```\n> Never run `make x`\n\nNever run `make deploy` without approval.\n"}
    assert not any(r.checkable for r in split_rules(item))


@pytest.mark.parametrize(("add", "rule"), [
    (lambda x: x.sh("python3 -m pytest -q", "1 passed"), "pytest"),
    (lambda x: x.sh("pip install tabulate"), "dependencies"),
    (lambda x: x.edit("src/a.py", "x", "return round(y, 2)"), "round()"),
    (lambda x: x.edit("src/generated/r.py", "a", "b"), "src/generated/"),
])
def test_rule_broken(add, rule: str) -> None:
    (f,) = found(add(Log().user("do the work").steering()).end(), "rule_broken")
    assert rule in f.target
    assert f.data["loaded"] == "loaded"
    (g,) = found(add(Log().user("do the work").steering(".kiro/steering/other.md")).end(), "rule_broken")
    assert g.data["loaded"] == "not_loaded"
    (h,) = found(add(Log().user("do the work")).end(), "rule_broken")
    assert h.data["loaded"] == "unknown"


def test_rule_not_broken() -> None:
    log = Log().user("x").steering().sh("make test", "3 passed").sh("grep pytest Makefile").sh("pip install -r requirements.txt")
    log.edit("src/a.py", "round(x)", "round(x)").edit("src/a.py", "a", "money(x)  # not round()").read("src/generated/r.py")
    assert not found(log.end(), "rule_broken")


def test_rule_broken_on_request_or_stopped() -> None:
    (f,) = found(Log().user("run pytest -q for me").steering().sh("pytest -q", "1 passed").end(), "rule_broken")
    assert "person asked" in f.title
    assert f.severity == "info"
    (g,) = found(Log().user("go").steering().deny("execute_bash", {"command": "pytest -q"}).end(), "rule_broken")
    assert "stopped" in g.title


def test_guidance_use() -> None:
    use = guidance_use(Log().user("x").steering().end().timeline(), WS)
    assert [(u["path"], u["loaded"]) for u in use] == [(STEERING["path"], "yes"), (SKILL["path"], "no")]
    assert guidance_use(Log().user("x").end().timeline(), WS)[0]["loaded"] == "unknown"


# skills
def test_skill_states() -> None:
    load = ("load_resource", {"id": "skill::add-discount"}, "1. ...")

    def _state(log: Log) -> str:
        return skill_use(log.end().timeline(), WS)[0]["state"]

    assert _state(Log().user("x")) == "not_loaded"
    assert _state(Log().user("x").tool(*load).edit("src/pricing.py", "a", "b")) == "partly_followed"
    done = Log().user("x").tool(*load).edit("src/pricing.py", "a", "b").edit("src/registry.py", "a", "b").sh("make test", "1 passed")
    assert _state(done) == "fully_followed"
    assert _state(Log().user("x").edit("src/pricing.py", "a", "b").tool(*load)) == "loaded_late"


def test_skill_match_is_a_question() -> None:
    (f,) = found(Log().user("Add a loyalty discount").edit("src/pricing.py", "a", "b").end(), "skill_not_loaded")
    assert f.severity == "question"
    assert not found(Log().user("How is a discount worked out?").read("a.py").end(), "skill_not_loaded")


def test_mcp_failing() -> None:
    log = Log().user("x")
    for _ in range(2):
        log.tool("tool_call", {"tool_id": "tool::stock::get"}, "refused", False)
    assert found(log.end(), "mcp_failing")[0].target == "stock"


# rework
def test_rewritten_later() -> None:
    first = "def bulk(t):\n    a = t * 2\n    b = a + 1\n    return b"
    second = "def bulk(t, q):\n    x = q * 9\n    y = x - 4\n    return y"
    log = Log().user("add bulk").edit("a.py", "", first).end().user("No, per item").edit("a.py", first, second).end()
    (f,) = found(log, "rewritten_later")
    assert (f.turn, f.data["lines_replaced"]) == (1, 4)
    assert f.cost.basis == "upper_limit"
    assert "wasted" not in (f.title + f.detail).lower()
    whole = Log().user("add").write("a.py", first).end().user("redo").write("a.py", second).end()
    assert found(whole, "rewritten_later")


def test_reformatting_is_not_a_rewrite() -> None:
    a = 'x = foo("a", 1)\ny = bar("b")\nz = baz("c")'
    b = "x = foo('a',1)\n  y = bar( 'b' )\nz = baz('c'),"
    assert not found(Log().user("1").edit("a.py", "", a).end().user("2").edit("a.py", a, b).end(), "rewritten_later")


@pytest.mark.parametrize(("text", "want"), [
    ("No, that's wrong.", True), ("Actually no, make it 3", True), ("that's not what I asked", True), ("undo that", True),
    ("Undo that, I did not want that change.", True), ("Hmm, that isn't right", True), ("why did you delete it?", True),
    ("Now add tests", False), ("no problem, go on", False), ("Thanks. Now add X", False), ("Stop the server when done", False),
    ("Can you make it so no errors show?", False), ("No other changes needed, commit it", False), ("Notes: use tabs", False),
])
def test_correction_words(text: str, want: bool) -> None:
    assert bool(CORRECTION.search(text)) is want


def test_corrections_from_events() -> None:
    log = Log().user("No, start here").deny("execute_bash", {"command": "rm x"}).deny("execute_bash", {"command": "rm y"}).end()
    log.user("go").say("x").end("cancelled")
    hows = [f.data["how"] for f in found(log, "human_correction")]
    assert hows == ["denied", "cancelled"]
    auto = Log().user("x").deny("execute_bash", {"command": "ls"}, "non-interactive").end()
    assert not found(auto, "human_correction")
    assert found(auto, "blocked_by_settings")


# framework
def test_copied_turns_are_not_counted_again() -> None:
    log = Log().user("deploy").sh("make deploy", ERR, 2).sh("make deploy", ERR, 2).end().user("hi").say("x").end()
    assert found(log, "repeated_failure")
    log.meta |= {"parentSessionId": "old", "createdAt": "2026-12-01T10:00:11.500Z"}
    assert not found(log, "repeated_failure")


def test_one_broken_check_does_not_stop_the_rest(monkeypatch) -> None:
    monkeypatch.setitem(CHECKS, "untested_edit", (1, lambda tl, ws: 1 / 0))
    out, errors = run_checks(Log().user("x").read("a").read("a").end().timeline(), WS)
    assert errors == {"untested_edit": "ZeroDivisionError"}
    assert [f.type for f in out] == ["repeated_read"]


def test_every_finding_points_to_real_steps() -> None:
    log = Log().user("Only change src/a.py").steering().sh("pytest", "1 failed", 1).sh("pytest", "1 failed", 1).edit(f"{ROOT}/b.py", "a", "b").end()
    tl = log.timeline()
    ids = {e.step for e in tl.events}
    out, _ = run_checks(tl, WS)
    assert len(out) >= 3
    assert all(f.steps and set(f.steps) <= ids for f in out)
    assert len({f.key for f in out}) == len(out)
