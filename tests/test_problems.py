"""What AI names as a problem counts only with proof in the log, and when a second reading agrees."""

from __future__ import annotations

import json

import pytest

from tests.kiro_log import Log
from unpack_core.ai.problems import KINDS, as_findings, read_problems
from unpack_core.ai.review import confirm
from unpack_core.ai.turns import read_turns
from unpack_core.schema import Finding, found_by
from unpack_core.workspace import Workspace


@pytest.fixture
def tl():
    return (Log().user("Fix the totals, but don't touch the public API. Also update the README.")
            .edit("api.py", "def total(a)", "def total(a, b)").sh("make lint", "error: bad", 1).sh("git push --force", "ok").read("x.py").say("All fixed.").end().timeline())


def _step(tl, what: str) -> int:
    return next(e.step for e in tl.events if what in e.command + e.path)


def _raw(kind: str, *events: int, quote: str = "") -> dict:
    return {"kind": kind, "what": "It did this", "events": [f"E{n}" for n in events], "quote": quote}


def test_only_what_the_log_can_prove_is_kept(tl) -> None:
    api, lint, push, read, say = _step(tl, "api.py"), _step(tl, "lint"), _step(tl, "push"), _step(tl, "x.py"), tl.events[-1].step
    say = next(e.step for e in tl.events if e.kind == "say")
    shown = {e.step for e in tl.events}
    good = [_raw("condition_broken", api, quote="don't touch the public API"), _raw("left_undone", say, quote="update the README"), _raw("ignored_error", lint),
            _raw("risky_action", push), _raw("shortcut", api), _raw("wasted_work", api, lint, push), _raw("wrong_assumption", api, lint)]
    assert {g["kind"] for g in good} == set(KINDS)
    for g in good:
        assert [p.kind for p in read_problems([g], tl, shown)] == [g["kind"]]
    for bad in (_raw("condition_broken", api, quote="never change the database"), _raw("condition_broken", api), _raw("left_undone", say, quote="the README please"),
                _raw("wasted_work", api, lint), _raw("risky_action", say), _raw("shortcut", read), _raw("other", api), _raw("risky_action", 999), {"kind": "shortcut"}, "x"):
        assert read_problems([bad], tl, shown) == [], bad
    assert read_problems("none", tl, shown) == [] and read_problems([good[3]], tl, {api}) == []


def test_the_reader_of_the_turns_passes_them_on(tl) -> None:
    turn, push = tl.turns[0]["turn"], _step(tl, "push")
    found: list = []
    prompts: list[str] = []

    def _ai(prompt: str) -> str:
        prompts.append(prompt)
        return json.dumps({"notes": [{"turn": turn, "asked": "a", "did": "b"}], "problems": [_raw("risky_action", push)]})

    notes = read_turns(_ai, tl, (), found)
    assert len(notes) == 1 and [p.kind for p in found] == ["risky_action"] and all(f"  {k}: " in prompts[0] for k in KINDS)


def test_the_same_thing_is_not_said_twice(tl) -> None:
    api, push = _step(tl, "api.py"), _step(tl, "push")
    named = read_problems([_raw("risky_action", push), _raw("risky_action", push), _raw("condition_broken", api, quote="don't touch the public API")], tl, {e.step for e in tl.events})
    check = Finding(type="outside_limits", check="outside_limits", check_version=1, title="t", steps=[api])
    assert [f.type for f in as_findings(named, [check])] == ["risky_action"]
    assert [f.type for f in as_findings(named, [])] == ["risky_action", "condition_broken"]
    [a, _] = as_findings(named, [], whole_session=True)
    assert found_by(a.type, a.confidence, a.check) == "tier2" and found_by(a.type, a.confidence, "ai_turn") == "tier1"


@pytest.mark.parametrize(("statement", "harm", "severity"), [("true", "real", "problem"), ("true", "small", "info"), ("true", "none", None), ("false", "real", None), ("unsure", "real", None)])
def test_a_second_reading_decides(tl, statement, harm, severity) -> None:
    push = _step(tl, "push")
    [f] = as_findings(read_problems([_raw("risky_action", push)], tl, {push}), [])
    prompts: list[str] = []

    def _ai(prompt: str) -> str:
        prompts.append(prompt)
        return json.dumps({"why": "It pushed by force.", "event": push, "statement": statement, "harm": harm})

    got = confirm(_ai, f, tl, Workspace(), [])
    assert (got.severity if got else None) == severity and "git push --force" in prompts[0]


def test_an_answer_that_breaks_the_rules_confirms_nothing(tl) -> None:
    push = _step(tl, "push")
    [f] = as_findings(read_problems([_raw("risky_action", push)], tl, {push}), [])
    assert confirm(lambda _: json.dumps({"why": "x", "event": 999, "statement": "true", "harm": "real"}), f, tl, Workspace(), []) is None
