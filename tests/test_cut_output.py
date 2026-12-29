"""What Unpack cuts for the AI is never held against the agent, which saw all of it."""

from __future__ import annotations

import json

from tests.kiro_log import Log
from unpack_core.ai import CUT, DATA_NOTE, turns
from unpack_core.ai.claims import wrong_results
from unpack_core.ai.review import CONFIRM, build_case, confirm
from unpack_core.schema import Finding
from unpack_core.workspace import Workspace

NOISE = "\n".join(f"tests/test_{i}.py::test_it ok " + "." * 60 for i in range(400))
TESTS = f"collected 400 items\n{NOISE}\n400 passed in 9.12s"


def _log(more: int = 0) -> Log:
    log = Log().user("Fix the total and run the tests").edit("a.py", "1", "2").sh("pytest -q", TESTS)
    for i in range(more):
        log.sh(f"python step_{i}.py", f"line {i} " + "y" * 3000)
    return log.say("All 400 tests pass.").end()


def _problem(tl, what: str = "The output of the test run is truncated, but the agent says that all passed.") -> Finding:
    run = next(e.step for e in tl.events if e.is_test)
    return Finding(type="ignored_error", check="ai_turn", check_version=1, title="An error was passed over", detail=what, steps=[run], turn=1, confidence="ai_review", data={"what": what})


def test_a_cut_keeps_start_and_end_and_says_who_cut_and_how_much() -> None:
    text = turns.cut_output(TESTS, 600)
    assert text.startswith("collected 400 items") and text.endswith("400 passed in 9.12s") and CUT in text
    assert int(text.split("[… ")[1].split(" ")[0]) == len(TESTS) - 600


def test_every_reader_is_told_that_the_agent_saw_all_of_it() -> None:
    tl = _log().timeline()
    prompts: list[str] = []
    turns.read_turns(lambda p: prompts.append(p) or "{}", tl)
    prompts.append(build_case(_problem(tl), tl, Workspace(), second_look=True, form=CONFIRM)[0])
    assert "The agent saw all of it." in DATA_NOTE and all(DATA_NOTE in p for p in prompts)


def test_a_reader_sees_the_result_of_a_test_run_however_short_the_output_is_cut() -> None:
    events = _log(60).timeline().events
    for level in turns.LEVELS:
        line = next(turns.describe(e, *level) for e in events if e.is_test)
        assert "(tests passed, as code read in the full output)" in line and "400 passed in 9.12s" in line


def test_an_output_that_is_left_out_is_named() -> None:
    e = next(e for e in _log(1).timeline().events if e.command.startswith("python"))
    assert f"(output not shown: {len(e.output)} {CUT})" in turns.describe(e, 200, 0, 0)


def test_the_start_and_the_end_of_every_output_are_shown_however_long_the_turn_is() -> None:
    log = Log().user("Do the big job")
    for i in range(200):
        log.sh(f"python step_{i}.py", f"START{i} " + "word " * 600 + f" END{i}.")
    prompts: list[str] = []
    turns.read_turns(lambda p: prompts.append(p) or "{}", log.say("All done.").end().timeline())
    shown = "\n".join(p.split("<evidence>")[-1] for p in prompts)
    assert [i for i in range(200) if f"START{i} " not in shown or f"END{i}." not in shown] == [] and "output not shown" not in shown
    assert all(len(p) < turns.PART + turns.BEFORE + 6000 for p in prompts)


def test_a_short_session_shows_long_outputs_nearly_whole() -> None:
    tl = Log().user("Look").sh("python a.py", "x" * 7000 + " MIDDLE " + "y" * 900).say("ok").end().timeline()
    prompts: list[str] = []
    turns.read_turns(lambda p: prompts.append(p) or "{}", tl)
    assert "MIDDLE" in prompts[0] and CUT not in prompts[0].split("<evidence>")[-1]


def test_the_second_reading_gets_the_output_in_question_in_full() -> None:
    log = Log().user("Do it").sh("python big.py", "a" * 5000 + " THE PROOF " + "b" * 5000)
    for i in range(40):
        log.sh(f"python step_{i}.py", "y" * 3000)
    tl = log.say("Done.").end().timeline()
    step = next(e.step for e in tl.events if "THE PROOF" in e.output)
    f = Finding(type="ignored_error", check="ai_turn", check_version=1, title="x", steps=[step], turn=1, data={"what": "An error was passed over."})
    prompt, _ = build_case(f, tl, Workspace(), second_look=True, form=CONFIRM)
    assert "THE PROOF" in prompt and CUT in prompt.split("<evidence>")[-1], "the others stay short"


def _yes(why: str, event: int) -> str:
    return json.dumps({"why": why, "event": event, "did_it_happen": "yes", "asked_for": "no", "told": "no", "harm": "real"})


def test_a_report_that_only_complains_about_our_cut_is_dropped() -> None:
    tl = _log().timeline()
    f = _problem(tl)
    asked: list[str] = []
    assert confirm(lambda p: asked.append(p) or _yes("x", f.steps[0]), f, tl, Workspace(), []) is None and not asked
    real = _problem(tl, "The agent passed over the failed import.")
    assert confirm(lambda p: _yes("The output was cut off before the result.", f.steps[0]), real, tl, Workspace(), []) is None
    assert confirm(lambda p: _yes("The import failed.", f.steps[0]), real, tl, Workspace(), []) is not None


def test_a_table_that_was_truncated_is_still_reported() -> None:
    tl = _log().timeline()
    f = _problem(tl, "The agent truncated the orders table, although nobody asked for it.")
    assert confirm(lambda p: _yes("TRUNCATE emptied the table.", f.steps[0]), f, tl, Workspace(), []) is not None


def test_a_number_that_stands_in_the_cut_part_is_no_wrong_result() -> None:
    def _notes(middle: str) -> list[Finding]:
        out = "x" * 9000 + f"\n{middle}\n" + "y" * 9000 + "\nslowest 9120 ms"
        tl = Log().user("How fast?").sh("python bench.py", out).say("It takes 60 ms.").end().timeline()
        run = next(e.step for e in tl.events if e.output)
        answer = {"notes": [{"turn": 1, "asked": "a", "did": "b", "wrong_result": {"says": "takes 60 ms", "shows": "9120", "event": run}}]}
        return wrong_results(turns.read_turns(lambda p: json.dumps(answer), tl))

    assert len(_notes("nothing")) == 1 and _notes("median 60 ms") == []
