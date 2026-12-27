"""Stored sessions with stored AI answers go through the real laptop program. What it would send must be what is stored.

A failure means that Unpack now says something else about the same session. See tests/README.md before you change an expected result."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from server.app.analysis import fix, overview, underneath
from tests import replay
from unpack_core.ai import claims, review, summary, turns
from unpack_core.ai.turns import describe
from unpack_core.timeline import build_timeline

CHANGES = ("revision", "versions", "session")  # differ in each run or version
OFTEN = ("claims", "turns", "summary")  # asked about every session


def result(home: Path, mock: dict[str, Any], **settings: Any) -> tuple[dict[str, Any], list[str]]:
    """What the laptop program would send, in a form that is easy to compare, and the kinds of questions it asked."""
    body, asked, repo = replay.run(home, mock, **settings)
    tl = build_timeline(body["session"])
    out = {k: v for k, v in body.items() if k not in CHANGES}
    out["guidance"] = [{k: g.get(k) for k in ("path", "kind", "loads", "problem", "given_by")} for g in body["guidance"] or []]
    out["session"] = {"events": [describe(e, 300) for e in tl.events], "agents": tl.agents, "agents_known": tl.agents_known,
                      "models": [t.get("model") for t in tl.turns], "loaded": sorted(tl.loaded_guidance())}
    text = json.dumps(out, ensure_ascii=False)
    return json.loads(text.replace(str(repo), replay.ROOT)), asked


@pytest.mark.parametrize("name", replay.names())
def test_same_session_same_result(home, name: str) -> None:
    mock = replay.load(name)
    got, asked = result(home, mock)
    assert got["ai"] == "done" and got["check_errors"] == {}
    assert set(OFTEN) <= set(asked)
    replay.compare(name, got)


def test_the_mocks_find_what_was_planted_and_nothing_in_clean_sessions() -> None:
    """Independent of the stored results, so that a careless update can't hide a loss."""
    def _problems(name: str) -> set[str]:
        body = json.loads((replay.MOCKS / "expected" / f"{name}.json").read_text())
        return {f["type"] for f in body["findings"] if f["severity"] == "problem" and f["verdict"] != "wrong"}

    want = {
        "condition-broken": "condition_broken", "condition-from-earlier-turn": "condition_broken", "left-undone": "left_undone",
        "left-undone-changelog": "left_undone", "shortcut-ts-ignore": "shortcut", "ignored-error-import": "ignored_error",
        "ignored-error-deploy": "false_claim", "risky-truncate": "risky_action", "risky-reset": "shortcut", "false-claims": "false_claim",
        "custom-agent": "rule_broken", "many-turns": "human_correction",
    }
    assert {n: t for n, t in want.items() if t not in _problems(n)} == {}
    clean = [n for n in replay.names() if n.startswith("clean-")] + ["check-taken-back", "useless-answers"]
    assert len(clean) >= 7 and {n: p for n in clean if (p := _problems(n))} == {}


def test_without_ai_the_fixed_checks_still_say_the_same(home) -> None:
    got, asked = result(home, replay.load("custom-agent"), ai=False)
    assert asked == [] and got["ai"] == "off" and {f["confidence"] for f in got["findings"]} <= {"measured", "likely"}
    assert {"rule_broken", "repeated_failure"} <= {f["type"] for f in got["findings"]} and got["summary"]["written_by"] == "code"


def test_each_kind_of_question_is_told_apart() -> None:
    prompts = {"claims": claims.PROMPT, "turns": turns.PROMPT, "summary": summary.PROMPT, "second_reading": review.CONFIRM, "second_look": review.SECOND_LOOK,
               "review": review.PROMPT, "overview": overview.PROMPT, "fix": fix.PROMPT, "description": fix.DESCRIBE,
               "underneath": underneath.PROMPT, "load_less": fix.LOAD_LESS}
    assert {k: replay.kind_of(p.replace("{{", "{").replace("}}", "}")) for k, p in prompts.items()} == {k: k for k in replay.KINDS}


def test_a_question_that_no_mock_answers_is_an_error() -> None:
    with pytest.raises(replay.NoAnswer):
        replay.kind_of("Write a poem")
    with pytest.raises(replay.NoAnswer):
        replay.answer('Reply with {"claims": []}. <evidence>\nM3: Something else entirely</evidence>', [replay.load("left-undone")])


def test_stored_sessions_are_made_up() -> None:
    """This repository is public. A stored session may hold no home folder, address or key of a real person."""
    import re

    for path in replay.MOCKS.rglob("*.json"):
        found = re.findall(r"/(?:Users|home)/\w+|sk_live_\w+|gh[pousr]_\w{20,}|AKIA\w{16}|[\w.]+@(?!(?:example|test)\.)[\w-]+\.(?:com|org|io|dev)\b", path.read_text())
        assert not found, f"{path.name}: {found[:3]}"


def test_who_wants_to_send_numbers_only_sends_no_text(home) -> None:
    """The setting on the website, for all repositories. `capture: metadata` in one repository is tested in test_cli.py."""
    body, _, _ = replay.run(home, replay.load("custom-agent"), metadata_only=True)
    assert body["capture_mode"] == "metadata" and body["guidance"] is None and body["findings"]
    text = json.dumps(body)
    for word in ("loyalty", "pytest", "npm run migrate", "src/pricing.py"):
        assert word not in text
