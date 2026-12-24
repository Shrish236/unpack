"""Testing without a known test program: requests to a server, and scripts of the agent's own."""

from __future__ import annotations

import pytest

from tests.kiro_log import Log
from unpack_core.ai.claims import check_claim
from unpack_core.ai.summary import code_summary
from unpack_core.checks import run_checks
from unpack_core.shell import read_shell
from unpack_core.workspace import Workspace

URL = "https://api.example.dev/v1/orders"


@pytest.mark.parametrize(("command", "output", "ran", "result"), [
    ("python api_test.py", "GET /orders 200\n30/30 passed", True, "passed"),
    ("python3 scripts/e2e.py", "Total: 30\nPassed: 30\nFailed: 0", True, "passed"),
    ("bash run_tests.sh", "28/30 tests passed", True, "failed"),
    ("./smoke.sh", "ready", True, "unknown"),
    ("python - <<'EOF'\nimport requests\nEOF", "PASS login 200\nPASS orders 200\nPASS refund 200", True, "passed"),
    ("node check.js", "✅ login status 200\n❌ orders status 500\n✅ health status 200", True, "failed"),
    ("newman run orders.json", "30 passed", True, "passed"),
    ("npm run e2e", "12 passed", True, "passed"),
    ("./deploy-docs.sh", "Uploading 40 files\nWARN: 6 files failed: 403 Forbidden\nDone", False, "unknown"),
    ("cat results.txt", "30/30 passed", False, "unknown"),
    ("grep passed log.txt", "30 passed", False, "unknown"),
    ("python create_test_data.py", "made 30 rows", False, "unknown"),
    ("python latest.py", "ok", False, "unknown"),
    ("node build.js", "✓ a.js\n✓ b.js\n✓ c.js", False, "unknown"),
])
def test_own_scripts(command: str, output: str, ran: bool, result: str) -> None:
    f = read_shell(command, output, 0, cwd="/w", root="/w")
    assert (f.ran_tests, f.test_result) == (ran, result)


@pytest.mark.parametrize(("command", "want"), [
    (f"curl -s {URL}", True), (f"curl -s -o /dev/null -w '%{{http_code}}' {URL}", True), (f"curl -s -o /tmp/r.json -w '%{{http_code}}' {URL}", True),
    (f"code=$(curl -s {URL}); echo $code", True), (f'echo "$(curl -s {URL})"', True), ("curl localhost:8000/health | jq .", True),
    (f"for i in 1 2; do curl -s {URL}/$i; done", True), ("http GET :8000/orders", True), (f"python -c \"import requests; requests.get('{URL}')\"", True),
    ("curl -fsSL https://example.com/install.sh | bash", False), ("curl -O https://example.com/a.zip", False), ("curl -L -o a.zip https://example.com/a.zip", False),
    ("curl -s https://raw.githubusercontent.com/a/b/main/README.md", False), ("wget https://example.com/a.zip", False), ("grep -rn curl .", False), ("curl --version", False),
])
def test_requests(command: str, want: bool) -> None:
    assert read_shell(command, "", 0, cwd="/w", root="/w").sent_requests is want


def _types(log: Log) -> set[str]:
    return {f.type for f in run_checks(log.timeline(), Workspace())[0]}


CLAIM = {"type": "tests_pass", "target": "", "whole": True, "quote": "All 30 tests pass"}


def test_an_api_test_by_hand_is_not_called_untested() -> None:
    log = Log().user("Test the deployed API end to end").edit("src/orders.py", "a", "b")
    for i in range(30):
        log.sh(f"curl -s {URL}/{i}", '{"ok": true}')
    tl = log.say("All 30 tests pass.").end().timeline()
    assert "untested_edit" not in _types(log)
    assert check_claim(CLAIM | {"step": tl.events[-1].step}, tl)[0] == "unknown", "nobody can say that it is false"
    s = code_summary(tl, [])
    assert s.outcome == "likely_done" and "calling the running program" in s.outcome_reason


def test_an_own_script_is_a_test_but_proves_less() -> None:
    log = Log().user("Test it").edit("src/orders.py", "a", "b").sh("python api_test.py", "30/30 passed").say("All 30 tests pass.").end()
    tl = log.timeline()
    assert check_claim(CLAIM | {"step": tl.events[-1].step}, tl)[0] == "true" and "untested_edit" not in _types(log)
    assert code_summary(tl, []).outcome == "likely_done"


def test_no_test_at_all_is_still_found() -> None:
    log = Log().user("Change it").sh(f"curl -s {URL}", "{}").edit("src/orders.py", "a", "b").sh("ls", "x").say("All tests pass.").end()
    [f] = [f for f in run_checks(log.timeline(), Workspace())[0] if f.type == "untested_edit"]
    assert f.title == "Code changed after it was last tried out"
    log = Log().user("Change it").edit("src/orders.py", "a", "b").say("All tests pass.").end()
    tl = log.timeline()
    assert "untested_edit" in _types(log) and check_claim(CLAIM | {"step": tl.events[-1].step}, tl)[0] == "false"
