from __future__ import annotations

import json

from scripts import score
from tests.kiro_log import SNAPSHOT, Log


def _example(folder, name: str, log: Log, expected: list[str], **kw) -> None:
    d = folder / name
    d.mkdir()
    (d / "session.ndjson").write_text(log.atif())
    (d / "workspace.json").write_text(json.dumps({"guidance": SNAPSHOT, "facts": {}}))
    (d / "labels.json").write_text(json.dumps({"expected": expected, "unsure": [], "reviewed": True} | kw))


def test_scoring_and_the_bar_for_release(tmp_path) -> None:
    broke = Log().user("Check").steering().sh("pytest -q", "3 passed").say("ok").end()
    _example(tmp_path, "a", broke, ["rule_broken"])
    _example(tmp_path, "b", broke, [])
    _example(tmp_path, "c", Log().user("Check").say("ok").end(), ["rule_broken"])
    _example(tmp_path, "d", broke, [], unsure=["rule_broken"])
    _example(tmp_path, "e", broke, [], reviewed=False)
    assert score.score(tmp_path)["rule_broken"] == {"right": 1, "wrong": 1, "missed": 1}
    assert score.ready({"right": 9, "wrong": 1, "missed": 5}) and not score.ready({"right": 9, "wrong": 0, "missed": 0})
    assert not score.ready({"right": 17, "wrong": 3, "missed": 0})
