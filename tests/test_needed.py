"""Tier 2 names the rules and skills that were loaded although a session had nothing to do with them."""

from __future__ import annotations

import json

import pytest

from tests.kiro_log import Log
from unpack_core.ai.needed import SMALL, candidates
from unpack_core.ai.summary import ai_summary, code_summary
from unpack_core.schema import Finding, found_by
from unpack_core.workspace import Workspace

MAIL = ".kiro/steering/mail.md"
LONG = "# Mail templates\n" + "Every mail has a subject, a greeting and a footer with the address. " * 12


def _item(path: str = MAIL, text: str = LONG, **more) -> dict:
    return {"path": path, "kind": "steering", "scope": "workspace", "content_hash": "m1", "name": "mail", "loads": "always", "text": text} | more


def _log(command: str = "make test"):
    return Log().user("Make the button blue").steering(MAIL).edit("web/button.css", "red", "blue").sh(command, "3 passed").say("Done.").end().timeline()


def _answer(**more) -> str:
    return json.dumps({"goal": "A blue button", "summary": "It is blue now.", "match": "done", "started_by": "person"} | more)


def test_a_file_without_a_part_in_the_session_becomes_a_small_note() -> None:
    tl, asked = _log(), []
    given = candidates(tl, Workspace(guidance=[_item()]), [])

    def _ask(prompt: str) -> str:
        asked.append(prompt)
        return _answer(unneeded=[{"file": "F1", "why": "F1 is about mails; this session changed a button."}, {"file": "F9", "why": "x"}, {"file": "F1", "why": ""}, "F1"])

    _, [note] = ai_summary(_ask, tl, [], code_summary(tl, []), given=given) or (None, [])
    assert "F1 .kiro/steering/mail.md: Mail templates. Every mail" in asked[0] and '"unneeded": [' in asked[0]
    assert (note.type, note.target, note.severity, note.data["file"]) == ("loaded_unneeded", MAIL, "info", MAIL)
    assert note.detail == "The file is about mails; this session changed a button. It took about 200 tokens of the agent's context."
    assert found_by(note.type, note.confidence, note.check) == "tier2"


def test_nothing_is_asked_when_no_file_comes_into_question() -> None:
    tl, asked = _log(), []
    _, extra = ai_summary(lambda p: asked.append(p) or _answer(unneeded=[{"file": "F1", "why": "x"}]), tl, [], code_summary(tl, [])) or (None, [None])
    assert "unneeded" not in asked[0] and "Loaded files" not in asked[0] and extra == []


@pytest.mark.parametrize(("item", "command"), [
    (_item(text="Short."), "make test"),
    (_item(path=".kiro/steering/other.md"), "make test"),  # the log doesn't show that it was loaded
    (_item(not_opened=True), "make test"),
    (_item(text=LONG + "Run `make mails` first."), "make mails"),
    (_item(text=LONG + "Styles are in `web/`."), "make test"),
    (_item(text=LONG + "Styles are in `button.css`."), "make test"),
])
def test_files_that_code_can_clear_are_not_asked_about(item, command) -> None:
    assert len(LONG) >= SMALL and candidates(_log(command), Workspace(guidance=[item]), []) == []


def test_a_file_whose_rule_was_broken_was_needed() -> None:
    broken = Finding(type="rule_broken", check="rules", check_version=1, title="x", data={"rule": {"path": MAIL, "text": "x"}})
    assert candidates(_log(), Workspace(guidance=[_item()]), []) and not candidates(_log(), Workspace(guidance=[_item()]), [broken])


def test_a_command_must_be_the_same_and_not_only_begin_alike() -> None:
    assert candidates(_log("make test-all"), Workspace(guidance=[_item(text=LONG + "Run `make test`.")]), [])


def test_a_new_question_does_not_pay_for_the_old_ones_again(tmp_path, monkeypatch) -> None:
    """Stored answers stay valid when only another question changed. Before, every new version asked everything anew."""
    import hashlib

    from cli.kiro.ai import KiroAI
    from cli.store import Store

    monkeypatch.setenv("UNPACK_STATE_DIR", str(tmp_path))
    store = Store()
    store.keep_answer(hashlib.sha256(b"9|m|What happened?").hexdigest(), "An answer from version 0.4.0")
    assert KiroAI(store, model="m")("What happened?") == "An answer from version 0.4.0"
