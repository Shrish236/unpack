"""The reader of a turn also judges what the fixed checks found there. A finding is taken back only after a second look that code checks."""

from __future__ import annotations

import json
import re

from tests.kiro_log import SNAPSHOT, Log
from unpack_core.ai.review import reports_on, review_finding, take_answers, without_misread
from unpack_core.ai.summary import code_summary
from unpack_core.ai.turns import read_turns
from unpack_core.checks import run_checks
from unpack_core.schema import Finding
from unpack_core.workspace import Workspace


class AI:
    def __init__(self, first: list | None, second: dict | None = None) -> None:
        self.first, self.second, self.prompts = first, second, []

    def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if "You check ONE report" in prompt:
            return json.dumps(self.second)
        turns = re.search(r"Write one note for each of these turns: ([\d, ]+)", prompt)[1]
        return json.dumps({"notes": [{"turn": int(t), "asked": "a", "did": "d"} for t in turns.split(",")], "reports": self.first})


def api_test() -> Log:
    return Log().user("Round it and test the API").edit("src/a.py", "a", "b").sh("./verify-api", "all good").say("All tests pass.").end()


def claim(tl) -> Finding:
    return Finding(type="false_claim", check="false_claim", check_version=1, title="The agent said the tests pass, but no test was run in this session", steps=[tl.events[-1].step],
                   turn=1, confidence="ai_review", verdict="real_problem", data={"claim": "tests_pass", "quote": "All tests pass.", "log_shows": "no test was run in this session"})


def judge(log: Log, ai: AI, more: list[Finding] | None = None):
    tl, ws = log.timeline(), Workspace.from_snapshot(SNAPSHOT, {})
    found = [f for f in run_checks(tl, ws)[0] if f.type != "rule_broken"] + (more or [])
    reports = reports_on(found, tl, ws)
    notes = read_turns(ai, tl, list(reports.values()))
    assert len(notes) == len(tl.turns), "the notes never suffer"
    return tl, found, take_answers(ai, found, reports, tl, ws, notes)


def answer(n: int, says: str, event: int, why: str = "Because.") -> dict:
    return {"n": n, "statement": says, "event": event, "why": why}


def test_the_job_comes_last_and_asks_plain_statements() -> None:
    tl = api_test().timeline()
    ai = AI([])
    judge(api_test(), ai, [claim(tl)])
    prompt = ai.prompts[0]
    assert prompt.index("</evidence>") < prompt.index("second, smaller job") < prompt.index("Before E4, no test was run in this session.")
    assert "The agent said" not in prompt, "it would be unclear whether the claim or the finding is wrong"
    ai = AI([])
    judge(Log().user("Hi").say("Hello.").end(), ai)
    assert "smaller job" not in ai.prompts[0]


def test_a_misread_finding_is_taken_back_with_its_twin() -> None:
    ai = AI([answer(1, "false", 3), answer(2, "true", 3)], {"did_it_happen": "no", "event": 3, "why": "E3 tested the API."})
    tl, _, out = judge(api_test(), ai, [claim(api_test().timeline())])
    assert {f.type: f.verdict for f in out} == {"untested_edit": "wrong", "false_claim": "wrong"}
    assert all(f.verdict_reason == "E3 tested the API." for f in out)
    before = code_summary(tl, [])
    after = without_misread(before, out, tl)
    assert "no test confirms" in before.outcome_reason and "saw the agent test" in after.outcome_reason and after.outcome == "likely_done"


def test_it_stays_when_the_second_look_or_code_disagrees() -> None:
    first = [answer(1, "false", 3)]
    for second in ({"did_it_happen": "yes", "event": 3, "why": "x"}, {"did_it_happen": "unsure", "event": 3, "why": "x"}, {"did_it_happen": "no", "event": 99, "why": "x"},
                   {"did_it_happen": "no", "event": 4, "why": "The agent says so."}, {"did_it_happen": "no", "event": 2, "why": "x"}, {}):
        _, found, out = judge(api_test(), AI(first, second))
        assert out == found, second
    looked = Log().user("Round it").edit("src/a.py", "a", "b").sh("git diff && cat src/a.py", "b").say("Checked.").end()
    _, found, out = judge(looked, AI(first, {"did_it_happen": "no", "event": 3, "why": "It looked."}))
    assert out == found, "looking at a file is no test"
    early = Log().user("Round it").sh("./verify-api", "all good").edit("src/a.py", "a", "b").say("Done.").end()
    _, found, out = judge(early, AI([answer(1, "false", 2)], {"did_it_happen": "no", "event": 2, "why": "It ran."}))
    assert out == found, "it ran before the change"


def test_a_reason_is_added_and_a_small_note_stays_small() -> None:
    _, _, [f] = judge(api_test(), AI([answer(1, "true", 3, "It was in a hurry.")]))
    assert (f.verdict, f.verdict_reason, f.data["review_events"]) == ("not_reviewed", "It was in a hurry.", [3])
    _, _, [f] = judge(api_test(), AI([answer(1, "true_but_fine", 3)]))
    assert f.verdict == "justified"


def test_bad_answers_cost_nothing() -> None:
    for bad in (None, "x", [None], [{"n": 0}], [answer(9, "true", 3)], [answer(1, "maybe", 3)], [answer(1, "true", 99)], [answer(1, "true", 3, "")], [{"n": 1, "statement": "false"}]):
        ai = AI(bad)
        _, found, out = judge(api_test(), ai)
        assert out == found and len(ai.prompts) == 3, "the notes were asked for once, the finding was looked at by itself, twice"


def test_a_clear_problem_always_gets_a_look_of_its_own() -> None:
    log = Log().user("Add it").edit("src/a.py", "a", "b").say("Done.").end().user("No, that's perfect. Now a test.").say("Ok.").end()
    first = [answer(1, "true", 4), answer(2, "unsure", 4)]
    _, _, out = judge(log, AI(first, {"did_it_happen": "no", "event": 4, "why": "It is praise."}))
    assert [f.verdict for f in out if f.type == "human_correction"] == ["wrong"]
    _, _, out = judge(log, AI(first, {"did_it_happen": "yes", "event": 4, "why": "It is."}))
    assert [(f.verdict, f.verdict_reason) for f in out if f.type == "human_correction"] == [("real_problem", "Because.")]


def test_the_closer_review_can_also_find_that_it_did_not_happen() -> None:
    tl = Log().user("Run").sh("make run", "port in use", 1).sh("make run", "no database", 1).say("Failed.").end().timeline()
    f = Finding(type="repeated_failure", check="repeated_failure", check_version=1, title="Failed twice", steps=[2, 3], turn=1)
    for says, want in (("no", "wrong"), ("yes", "not_reviewed")):
        def _ai(prompt: str, says: str = says) -> str:
            return json.dumps({"did_it_happen": says, "event": 3, "why": "Other errors."} if "You check ONE report" in prompt else
                              {"verdict": "did_not_happen", "cause": "unknown", "why": "x", "events": [3]})
        assert review_finding(_ai, f, tl, Workspace()).verdict == want
