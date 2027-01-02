"""The recorded Claude Code sessions (tests/mocks/recordings/claude_code) are cleaned: no address, name, key, host, path, API id or system prompt is left.

A failure means a recording holds private data or was cleaned differently. See tests/mocks/recordings/claude_code/README.md for the rules."""

from __future__ import annotations

import json
import re
from pathlib import Path

RECORDED = Path(__file__).parent / "mocks" / "recordings" / "claude_code"

PRIVATE = re.compile(
    r"(?i)"
    r"[\w.+-]+@(?!example\.invalid)[\w-]+\.[\w.]+"  # an email address that is not made up
    r"|https?://(?!example\.invalid)"  # a web address that is not made up
    r"|claude\.ai/code|session_[0-9a-z]{8,}"  # links to sessions
    r"|(?<!\w)/(?:Users|home|root)/\w+|(?<!\w)/tmp/"  # paths of the machine the sessions were recorded on
    r"|(?<![a-z0-9_-])sk-[a-z0-9_-]{8,}|ghp_\w{8,}|eyj[a-z0-9_.-]{10,}|akia[0-9a-z]{12,}"  # keys and tokens
    r"|bearer [a-z0-9]|api[_-]?key\s*[=:]\s*\S|password\s*[=:]"  # keys in text
    r"|You are Claude Code, Anthropic|You are powered by the model"  # the start of the system prompt and of its model text
    r"|\b(?:msg|req|toolu)_(?!0{8,}\d*\b)[a-z0-9]{8,}"  # API response and tool ids; only the made-up form 0000... is allowed
    r"|<task-id>(?!task-example</task-id>)[^<]+"  # background task ids; only task-example is allowed
    r"|/tasks/(?!task-example\.output)[a-z0-9]+\.output|\(ID: (?!task-example\))[a-z0-9]+\)"  # the same task ids in paths and messages
)

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
MADE_UP_ID = "00000000-0000-4000-8000-"


def recorded_files() -> list[Path]:
    return sorted(p for p in RECORDED.rglob("*") if p.is_file() and p.name != "README.md")


def test_recorded_claude_code_files_hold_no_private_data() -> None:
    """Addresses, names, keys, paths, hosts, session links, kernel versions and the system prompt are all made up or removed."""
    found = []
    for path in recorded_files():
        text = path.read_text(encoding="utf-8")
        found += [f"{path.name}: {m.group(0)[:30]}" for m in PRIVATE.finditer(text)]
        found += [f"{path.name}: real id {m.group(0)[:13]}" for m in UUID.finditer(text) if not m.group(0).startswith(MADE_UP_ID)]
    assert not found, found[:10]


def test_every_recorded_line_is_json_and_every_side_file_belongs_to_a_session() -> None:
    """A half-written last line in a real log is normal, but the recorded files must all parse."""
    for path in recorded_files():
        if path.suffix == ".jsonl":
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    json.loads(line)
        parts = path.relative_to(RECORDED).parts
        if len(parts) > 2:  # case/<session id>/... belongs to case/<session id>.jsonl
            assert (RECORDED / parts[0] / f"{parts[1]}.jsonl").exists(), path


def test_a_real_looking_api_or_task_id_is_caught_and_a_made_up_one_is_not() -> None:
    """A response id from the service, or a background task id, names the recording machine's session, so it must be made up."""
    assert PRIVATE.search("msg_" + "Xq7" * 4)
    assert PRIVATE.search("req_" + "Xq7" * 4)
    assert PRIVATE.search("toolu_" + "Xq7" * 4)
    assert PRIVATE.search("<task-id>" + "bs7" * 3 + "</task-id>")
    assert PRIVATE.search("/tasks/" + "bs7" * 3 + ".output")
    assert PRIVATE.search("(ID: " + "bs7" * 3 + ")")
    assert not PRIVATE.search("msg_" + "0" * 20 + "1")
    assert not PRIVATE.search("toolu_" + "0" * 20 + "1")
    assert not PRIVATE.search("<task-id>task-example</task-id>")
    assert not PRIVATE.search("/tasks/task-example.output")


def test_a_made_up_key_is_caught_but_a_word_ending_in_sk_is_not() -> None:
    """The key pattern must not match inside words such as task-notification, or it damages good text."""
    made_up_key = "sk-" + "x" * 12
    assert PRIVATE.search(f"key {made_up_key} here")
    assert not PRIVATE.search("<task-notification>")
    assert not PRIVATE.search("the task-notification tag closes")
