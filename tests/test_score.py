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


def test_every_kind_of_result_is_scored() -> None:
    import re
    from pathlib import Path

    code = "".join(p.read_text() for p in Path("unpack_core/checks").glob("*.py"))
    assert dict(re.findall(r'type="([a-z_]+)", check="([a-z_]+)"', code)).items() <= score.TYPES.items()


def test_review_page_and_answers(tmp_path) -> None:
    import pytest

    _example(tmp_path, "a", Log().user("Check </script><b>").steering().sh("pytest -q", "3 passed").say("ok").end(), [], reviewed=False)
    html = score.page(tmp_path)
    data = html.split('<script id="data" type="application/json">')[1].split("</script>")[0]
    [s] = json.loads(data)["sessions"]
    assert [f["type"] for f in s["found"]] == ["rule_broken"] and s["events"][0]["text"] == "Check </script><b>"
    assert score.take(tmp_path, {"a": {"expected": ["rule_broken"], "unsure": []}}) == 1
    assert score.score(tmp_path)["rule_broken"]["right"] == 1
    with pytest.raises(SystemExit):
        score.take(tmp_path, {"../a": {"expected": [], "unsure": []}})


def test_adding_a_session_takes_the_secrets_out(tmp_path, repo, monkeypatch, capsys) -> None:
    import sys

    from tests.laptop import SECRET

    log = Log().user(f"Check with {SECRET}").steering().sh("pytest -q", "3 passed").say("ok").end()
    log.meta["workspacePaths"] = [str(repo)]
    kiro = tmp_path / "kiro" / "sess_1"
    kiro.mkdir(parents=True)
    (kiro / "session.json").write_text(json.dumps(log.meta))
    (kiro / "messages.jsonl").write_text("\n".join(log.lines))
    folder = tmp_path / "examples"

    def _run(*args: object) -> int:
        monkeypatch.setattr(sys, "argv", ["score", str(folder), *map(str, args)])
        return score.main()
    assert _run("--add", kiro, "--name", "one") == 0
    kept = "".join(p.read_text() for p in (folder / "one").iterdir())
    assert SECRET not in kept and json.loads((folder / "one/labels.json").read_text())["reviewed"] is False
    assert _run("--page", tmp_path / "page.html") == 0 and "Check with" in (tmp_path / "page.html").read_text()
    (tmp_path / "answers.json").write_text(json.dumps({"one": {"expected": [], "unsure": []}}))
    assert _run("--answers", tmp_path / "answers.json") in (0, 1)
    out = capsys.readouterr().out
    assert "for 1 sessions" in out and "rule_broken" in out and "status" in out
