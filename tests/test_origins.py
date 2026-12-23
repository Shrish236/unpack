"""Who ran a session: what the machine shows, what code settles, and what is left to the AI summary."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from cli.kiro.origins import Origins, same_wording
from cli.kiro.sessions import find_project
from cli.kiro.worktrees import Worktrees
from tests.kiro_log import Log
from tests.test_cli import home, write  # noqa: F401  (home is a fixture)
from tests.test_workflows import make, reading
from unpack_core.ai import how_it_ran
from unpack_core.ai.summary import ai_summary, code_summary
from unpack_core.kiro_atif import convert_kiro_session
from unpack_core.timeline import Timeline, build_timeline

TASK = "You are a careful engineer. Fix the ticket below, run the tests and answer with JSON only. Ticket: {}"


def at(folder: Path, start: int, end: int, **meta: object) -> None:
    f, zero = folder / "session.json", datetime(2026, 12, 1, 10, tzinfo=UTC)
    f.write_text(json.dumps(json.loads(f.read_text()) | {"createdAt": (zero + timedelta(seconds=start)).isoformat(),
                                                        "lastModifiedAt": (zero + timedelta(seconds=end)).isoformat()} | meta))


def of(o: Origins, folder: Path) -> dict[str, object]:
    return o.of(folder.name, json.loads((folder / "session.json").read_text()))


def test_a_script_that_starts_sessions_leaves_traces(home) -> None:  # noqa: F811
    runs = [write(home, home / f"repo{i}", Log().user(TASK.format(f"SHOP-{i} in src/a{i}.py")).say("ok").end(), f"sess_run{i}") for i in range(3)]
    at(runs[0], 0, 100)
    at(runs[1], 104, 200)
    at(runs[2], 150, 300)
    mine = [write(home, home / "blog", Log().user(text).say("ok").end(), sid) for sid, text in (("sess_a", "continue"), ("sess_b", "continue"))]
    at(mine[0], 0, 50)
    at(mine[1], 9000, 9100)
    o = Origins()
    assert of(o, runs[0]) == {"same_instructions": 2}
    assert of(o, runs[1]) == {"same_instructions": 2, "right_after": 4, "at_once": 1}
    assert of(o, mine[1]) == {}  # short messages repeat by themselves


def test_wording_without_what_a_script_fills_in() -> None:
    assert same_wording(TASK.format("SHOP-1 in src/a.py")) == same_wording(TASK.format("SHOP-22 in /x/lib/b.py"))
    assert same_wording("Fix the cart") != same_wording("Fix the tax")


def test_kiro_crew(home) -> None:  # noqa: F811
    crew = home / "kiro/crew"
    (crew / "runs/r1").mkdir(parents=True)
    (crew / "runs/r1/state.json").write_text(json.dumps({"session_id": "sess_run", "cwd": "/x"}))
    (crew / "runs/r1/broken").mkdir()
    (crew / "runs/r1/broken/state.json").write_text("[")
    (crew / "workspace/subagent-1").mkdir(parents=True)
    shop = make(home / "shop", "a.py")
    run = write(home, crew / "workspace/subagent-1", reading(shop / "a.py", shop / "a.py", shop / "a.py"), "sess_run")
    chat = write(home, shop, Log().user("Hi").say("ok").end(), "sess_chat")
    at(chat, 0, 1, agentMode="kirocrew")
    o = Origins()
    assert of(o, run) == {"tool": "Kiro Crew", "tool_run": True} and of(o, chat) == {"tool": "Kiro Crew"}
    p = find_project([str(crew / "workspace/subagent-1")], lambda: (run / "messages.jsonl").read_text(), Worktrees())
    assert (p.ref["name"], p.kind) == ("shop", "inside")
    log = Log().user("Go").say("ok").end()
    tl = timeline(log, {"tool": "Kiro Crew", "tool_run": True})
    assert tl.automatic and code_summary(tl, []).started_by == "program"
    assert not timeline(log, {"tool": "Kiro Crew"}).automatic  # it has a chat for people too


def timeline(log: Log, origin: dict[str, object] | None = None) -> Timeline:
    return build_timeline(convert_kiro_session(session_meta=log.meta, lines=log.lines, repo={"origin": origin or {}}))


def judged(tl: Timeline, **said: object) -> tuple[object, str]:
    prompts = []

    def _ask(prompt: str) -> str:
        prompts.append(prompt)
        return json.dumps({"goal": "g", "summary": "s", "match": "done"} | said)

    done = ai_summary(_ask, tl, [], code_summary(tl, []))
    assert done
    return done[0], prompts[0]


def test_the_summary_judges_what_code_cannot_know() -> None:
    tl = timeline(Log().user(TASK.format("SHOP-1")).say("{}").end(), {"same_instructions": 7, "right_after": 3})
    s, prompt = judged(tl, started_by="program", started_by_why="The same instructions began 7 other sessions.")
    assert (s.started_by, s.started_by_why) == ("program", "The same instructions began 7 other sessions.")
    assert "How it was run: 1 message to the agent; 7 other sessions on this machine began with the same instructions" in prompt and "began 3 s after" in prompt
    assert judged(tl)[0].started_by == "unclear"


@pytest.mark.parametrize("log", [Log().user("Go").mid("Stop, use the other file").say("ok").end(), Log().user("Go").deny("shell", {"command": "rm x"}).say("ok").end()])
def test_someone_who_stepped_in_is_a_person_whatever_ai_says(log) -> None:
    s, prompt = judged(timeline(log), started_by="program", started_by_why="x")
    assert s.started_by == "person" and "a person " in prompt


def test_waits_between_messages_are_measured() -> None:
    assert "seconds between an answer and the next message: 1" in how_it_ran(timeline(Log().user("Go").say("ok").end().user("And now?").say("ok").end()))
