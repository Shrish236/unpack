"""Workflow runs and worktrees: which repository they belong to, and who wrote the messages."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from cli.kiro.worktrees import Worktrees, _added
from cli.runner import Runner
from cli.store import Store
from tests.kiro_log import Log
from tests.test_cli import home, write  # noqa: F401  (home is a fixture)
from unpack_core.ai.claims import check_claim
from unpack_core.ai.review import describe
from unpack_core.ai.summary import ai_summary, code_summary, short_timeline
from unpack_core.checks import run_checks
from unpack_core.kiro_atif import convert_kiro_session
from unpack_core.strip import without_text
from unpack_core.timeline import Timeline, build_timeline


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@b.c", *args], cwd=cwd, check=True, capture_output=True)


def make(root: Path, *files: str, remote: bool = True) -> Path:
    for f in files:
        (root / f).parent.mkdir(parents=True, exist_ok=True)
        (root / f).write_text("x\n")
    git(root, "init", "-q")
    if remote:
        git(root, "remote", "add", "origin", f"https://github.com/acme/{root.name}.git")
    git(root, "add", ".")
    git(root, "commit", "-qm", "x")
    return root


def reading(*paths: object) -> Log:
    log = Log().user("Go")
    for p in paths:
        log.sh(f"cat {p}", "ok")
    return log.say("Done.").end()


def repos(home: Path) -> dict[str, tuple[str, str]]:  # noqa: F811
    store = Store()
    Runner(store, server="http://localhost:1", settings={"ai": False}).tick()
    out = {}
    for r in store.rows("SELECT id, repo FROM sessions"):
        body = store.rows("SELECT body FROM uploads WHERE session_id = ?", r["id"])[0]["body"]
        out[r["id"]] = (r["repo"], build_timeline(json.loads(_open(body))["session"]).run.get("worktree", ""))
    return out


def _open(body: bytes) -> bytes:
    import gzip

    return gzip.decompress(body) if body[:2] == b"\x1f\x8b" else body


def test_worktrees_belong_to_their_repository(home) -> None:  # noqa: F811
    shop = make(home / "code/shop", "README.md", "src/cart.py", "src/tax.py", "src/pay.py")
    make(home / "code/blog", "README.md", "posts/a.md")
    plain = make(home / "code/plain", "README.md", "one.py", remote=False)
    trees = home / "trees"
    git(shop, "worktree", "add", "-b", "still", str(trees / "still"))
    git(plain, "worktree", "add", "-b", "p", str(trees / "from-plain"))
    git(shop, "worktree", "add", "-b", "noted", str(trees / "noted"))
    subprocess.run(["rm", "-rf", str(trees / "noted")], check=True)  # deleted, not pruned
    write(home, shop, reading(shop / "src/cart.py"), "sess_main", 1000)
    write(home, home / "code/blog", reading("posts/a.md"), "sess_blog", 1000)
    write(home, plain, reading("one.py").user("Go on").sh(f'cd {shop} && git worktree add -b feat/x "{trees}/made" main', "ok").say("ok").end(), "sess_made", 1000)
    write(home, trees / "still", session := reading("src/cart.py"), "sess_still", 1000)
    write(home, trees / "from-plain", session, "sess_plain", 1000)
    write(home, trees / "noted", session, "sess_noted", 1000)
    write(home, trees / "made", session, "sess_in_made", 1000)
    write(home, home / "gone1", Log().user("Go").sh("git status", f"fatal: not a git repository: {shop}/.git/worktrees/gone1").say("ok").end(), "sess_error", 1000)
    write(home, home / "gone2", Log().user("Go").sh("git remote -v", "origin\thttps://github.com/acme/api.git (fetch)\norigin\thttps://github.com/acme/api.git (push)").say("ok").end(), "sess_remote", 1000)
    write(home, home / "gone3", reading(*(home / "gone3" / f for f in ("README.md", "src/cart.py", "src/tax.py", "src/pay.py"))), "sess_files", 1000)
    write(home, home / "shop-fix-1", reading(home / "shop-fix-1/src/cart.py"), "sess_name", 1000)
    write(home, home / "gone4", reading(home / "gone4/README.md"), "sess_unclear", 1000)
    write(home, home / "worktrees/abc", reading("a.py"), "sess_lost", 1000)
    child = write(home, home / "gone5", session, "sess_child", 1000)
    meta = json.loads((child / "session.json").read_text())
    (child / "session.json").write_text(json.dumps(meta | {"_meta": {"kiro": {"serverSession": {"role": "subagent", "ownerSessionId": "sess_main"}}}}))
    assert repos(home) == {
        "sess_main": ("acme/shop", ""), "sess_blog": ("acme/blog", ""), "sess_made": ("local/plain", ""),
        "sess_still": ("acme/shop", "still"), "sess_plain": ("local/plain", "from-plain"), "sess_noted": ("acme/shop", "noted"),
        "sess_in_made": ("acme/shop", "made"), "sess_error": ("acme/shop", "gone1"), "sess_remote": ("acme/api", "gone2"),
        "sess_files": ("acme/shop", "gone3"), "sess_name": ("acme/shop", "shop-fix-1"), "sess_unclear": ("local/gone4", ""),
        "sess_lost": ("local/unknown-repository", "abc"), "sess_child": ("acme/shop", "gone5"),
    }


@pytest.mark.parametrize(("command", "path"), [
    ("../x main && ls", "/w/x"), ("-b new --track .trees/y origin/main", "/w/shop/.trees/y"), ('\\"/t/a b\\" -b z", "description"', "/t/a b"),
    ("$DIR/x", None), ("--detach", None),
])
def test_where_a_worktree_was_made(command, path) -> None:
    hit = _added(command, "/w/shop")
    assert (str(hit[0]) if hit else None) == path


def test_nothing_known_is_no_error(home) -> None:  # noqa: F811
    assert Worktrees().find(home / "gone", "", []) is None


def step(log: Log, **meta: object) -> Timeline:
    log.meta["_meta"] = {"kiro": {"serverSession": {"role": "workflow-step", "ownerSessionId": "sess_0"}, "workflow": {
        "workflowId": "wf_1", "workflowName": "nightly", "nodeId": "fix", "nodePath": ["wf_1", "fix"], "type": "step"}}} | meta
    return build_timeline(convert_kiro_session(session_meta=log.meta, lines=log.lines))


def test_a_step_is_known_and_its_instructions_are_not_a_persons() -> None:
    asked = '<original_user_request>\n<message index="1">Make add() add</message>\n</original_user_request>'
    log = Log().rec("user", content="Fix add()", contextItems=[{"name": "Original user request", "content": asked}])
    log.turn_no = 1
    log.rec("turn_start").sh("echo 1 > calc.py", "").say("Done.").end()
    log.user("No, that's wrong. Fix it again").say("Done.").end()
    tl = step(log)
    assert tl.run == {"kind": "workflow_step", "run_id": "wf_1", "workflow": "nightly", "step": "fix", "started_by": "sess_0", "original_request": "Make add() add"}
    findings, errors = run_checks(tl)
    assert not errors and not {"human_correction", "untested_edit"} & {f.type for f in findings}
    assert describe(tl.users()[0]).startswith("E1 INSTRUCTION:")
    prompts = []

    def _ask(prompt: str) -> str:
        prompts.append(prompt)
        return json.dumps({"goal": "g", "summary": "s", "match": "done", "corrections": [tl.users()[1].step]})

    done = ai_summary(_ask, tl, findings, code_summary(tl, findings))
    assert done and done[0].human_corrections == 0 and done[1] == []
    assert "one step of an automated workflow" in prompts[0] and "Workflow: nightly" in prompts[0] and "Make add() add" in prompts[0]
    hidden = build_timeline(without_text(convert_kiro_session(session_meta=log.meta, lines=log.lines))).run
    assert hidden == {"kind": "workflow_step", "run_id": "wf_1", "started_by": "sess_0"}


def test_a_report_to_the_workflow_does_not_hide_the_answer() -> None:
    log = Log().user("Review add()").say("It is right.")
    log.rec("tool_call", toolCallId="t9", toolName="send_message", args={"sessionId": "parent", "message": "All good"}).rec("tool_result", toolCallId="t9", content="Message sent.")
    tl = step(log.end())
    assert (answer := tl.final_answer()) and answer.text == "It is right." and "text: All good" in short_timeline(tl)[0]


def test_a_person_can_step_in() -> None:
    tl = step(Log().user("Fix add()").mid("No, that's wrong").say("Done.").end())
    assert [f.type for f in run_checks(tl)[0]] == ["human_correction"]


def test_the_session_that_starts_a_workflow_is_a_persons() -> None:
    def _news(event: str, **body: object) -> dict[str, object]:
        return {"source": "steer", "content": json.dumps({"workflowId": "wf_1", **body}), "_meta": {"kiro": {"notification": {"kind": "workflow-progress", "eventType": event}}}}

    log = Log().user("Run the nightly workflow")
    log.rec("user", **_news("run_start", workflowName="nightly")).rec("user", **_news("node_complete", nodeId="fix", status="completed", capturedOutput="No, that's wrong"))
    log.say("It is done.").end()
    tl = build_timeline(convert_kiro_session(session_meta=log.meta, lines=log.lines))
    assert tl.run == {"kind": "person", "started": [{"run_id": "wf_1", "workflow": "nightly"}]}
    assert len(tl.users()) == 1 and len(tl.turns) == 1 and run_checks(tl)[0] == []
    claim = {"step": 99, "type": "tests_pass", "target": "", "whole": True}
    assert check_claim(claim, tl)[0] == "unknown"  # a step may have run them
    assert "fix: completed" in short_timeline(tl)[0]
    assert [e.text for e in tl.events if e.note == "workflow_news"] == ["Workflow: run start", "fix: completed\nNo, that's wrong"]


def test_a_plain_session_has_no_run() -> None:
    log = Log().user("Hi").say("Hello.").end()
    assert build_timeline(convert_kiro_session(session_meta=log.meta, lines=log.lines)).run == {}
