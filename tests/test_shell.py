"""Reading shell commands from their text only."""

from __future__ import annotations

import pytest

from unpack_core.shell import read_shell, same_error, with_home

ROOT = "/work/shop"


def sh(cmd: str, out: str = "", code: int | None = None):
    return read_shell(cmd, out, code, cwd=ROOT, root=ROOT)


@pytest.mark.parametrize(("cmd", "reads", "writes"), [
    ("cat src/a.py", ["src/a.py"], []),
    ("cat /work/shop/src/a.py", ["src/a.py"], []),
    ("cd src && cat a.py", ["src/a.py"], []),
    ("cat > src/a.py <<'EOF'\nx = 1 > 0\nEOF", [], ["src/a.py"]),
    ("cat <<EOF >> notes.md\nhello; rm -rf x\nEOF\necho ok", [], ["notes.md"]),
    ("echo hi > out.txt 2>&1", [], ["out.txt"]),
    ("make build 2>/dev/null", [], []),
    ("ls | tee log.txt", [], ["log.txt"]),
    ("sed -i 's/a/b/' src/a.py", [], ["src/a.py"]),
    ("sed -n '1,20p' src/a.py", ["src/a.py"], []),
    ("head -n 5 src/a.py", ["src/a.py"], []),
    ("grep -n foo src/a.py | head", [], []),
    ("cp a.py b.py", [], ["b.py"]),
    ("touch new.py", [], ["new.py"]),
    ("sort < in.txt", ["in.txt"], []),
])
def test_files(cmd: str, reads: list[str], writes: list[str]) -> None:
    f = sh(cmd)
    assert (f.reads, f.writes, f.understood) == (reads, writes, True)


def test_moves_and_deletes() -> None:
    assert sh("git mv a.py b.py").moves == [("a.py", "b.py")]
    assert sh("rm -rf build old.py").deletes == ["build", "old.py"]


def test_heredoc_body_is_text_not_commands() -> None:
    f = sh("cat > README.md <<EOF\nmake test\nrm -rf /\nEOF")
    assert f.written_text == {"README.md": "make test\nrm -rf /\n"}
    assert not f.ran_tests
    assert not f.deletes


@pytest.mark.parametrize("cmd", [
    "bash -c 'rm x'", "git stash", "find . -name '*.pyc' -delete", "echo 'unclosed", "rm *.pyc",
    "python3 -c \"open('a','w').write('x')\"", "python3 - <<'E'\nopen('a','w')\nE", "git checkout -- src",
])
def test_too_complex_is_unknown(cmd: str) -> None:
    assert not sh(cmd).understood


@pytest.mark.parametrize(("cmd", "out", "code", "result"), [
    ("make test | tail -5", "2 failed, 1 passed in 0.1s", 0, "failed"),
    ("make test", "3 passed in 0.01s", 0, "passed"),
    ("cd /work/shop && python3 -m pytest -q", "3 passed", 0, "passed"),
    ("pytest -q; echo done", "", 0, "unknown"),
    ("pytest -q", "collected 0 items\nno tests ran in 0.01s", 5, "unknown"),
    ("pytest", "bash: pytest: command not found", 127, "unknown"),
    ("npm test", "Tests: 1 failed, 4 passed", 1, "failed"),
    ("npx vitest run", "Tests  4 passed (4)", 0, "passed"),
    ("yarn test", "Tests:       5 passed, 5 total", 0, "passed"),
    ("npx jest", "Tests:       1 failed, 5 total", 1, "failed"),
    ("go test ./...", "ok  \texample.com/a\t0.01s", 0, "passed"),
    ("go test ./...", "--- FAIL: TestA\nFAIL", 1, "failed"),
    ("cargo test", "test result: ok. 4 passed; 0 failed; 0 ignored", 0, "passed"),
    ("cargo test", "test result: FAILED. 3 passed; 1 failed", 101, "failed"),
    ("mvn -q test", "Tests run: 4, Failures: 0, Errors: 0\nBUILD SUCCESS", 0, "passed"),
    ("./gradlew test", "BUILD FAILED\nThere were failing tests", 1, "failed"),
    ("PYTHONPATH=. timeout 60 .venv/bin/pytest -x", "1 passed", 0, "passed"),
    ("uv run pytest", "1 passed", 0, "passed"),
    ("make test && git push", "3 passed\nrejected", 1, "passed"),
    ("make test", "make: *** No rule to make target 'test'.  Stop.", 2, "unknown"),
    ("python3 -m unittest", "Ran 3 tests in 0.001s\n\nOK", 0, "passed"),
    ("docker compose exec api pytest -q", "3 passed", 0, "passed"),
    ("docker compose -f dev.yml run --rm -e CI=1 api pytest", "1 failed, 2 passed", 1, "failed"),
    ("docker-compose exec -T api python -m pytest", "3 passed", 0, "passed"),
    ("docker exec -it -w /app app npm test", "Tests: 3 passed", 0, "passed"),
    ("podman exec app sh -c 'cd /app && pytest -q'", "3 passed", 0, "passed"),
    ("pnpm -r test", "Tests  3 passed (3)", 0, "passed"),
    ("pnpm --filter web test", "Tests  3 passed (3)", 0, "passed"),
    ("npm --prefix web run test:unit", "Tests  3 passed (3)", 0, "passed"),
    ("npm test -w web", "Tests  3 passed (3)", 0, "passed"),
    ("yarn workspace web test", "Tests: 3 passed", 0, "passed"),
    ("npx turbo run test --filter=web", "Tests: 3 passed", 0, "passed"),
    ("npx nx test web", "Successfully ran target test for project web", 0, "passed"),
    ("npx lerna run test", "Tests: 3 passed", 0, "passed"),
    ("node --test src", "# pass 3\n# fail 0", 0, "passed"),
    ("node --test src", "# pass 2\n# fail 1", 1, "failed"),
    ("npx hardhat test", "  3 passing (1s)", 0, "passed"),
    ("just test", "3 passed", 0, "passed"),
    ("task test", "3 passed", 0, "passed"),
    ("hatch test", "3 passed", 0, "passed"),
    ("hatch run test", "3 passed", 0, "passed"),
    ("behave", "1 feature passed, 0 failed", 0, "passed"),
    ("robot tests/", "3 tests, 3 passed, 0 failed", 0, "passed"),
    ("composer test", "OK (3 tests, 3 assertions)", 0, "passed"),
    ("bin/rails test", "3 runs, 3 assertions, 0 failures, 0 errors, 0 skips", 0, "passed"),
    ("bundle exec rake spec", "3 examples, 1 failure", 1, "failed"),
    ("gotestsum", "DONE 3 tests in 1s", 0, "passed"),
    ("ginkgo ./...", "Ran 3 of 3 Specs in 0.1 seconds", 0, "passed"),
    ("flutter test", "All tests passed!", 0, "passed"),
    ("flutter test", "Some tests failed.", 1, "failed"),
    ("sbt test", "[success] Total time: 3 s", 0, "passed"),
    ("bazel test //...", "//a:t  PASSED in 0.1s", 0, "passed"),
    ("xcodebuild -scheme A test", "** TEST SUCCEEDED **", 0, "passed"),
    ("xcodebuild test -scheme A", "** TEST FAILED **", 65, "failed"),
    ("zig build test", "All 3 tests passed.", 0, "passed"),
    ("terraform test", "Success! 3 passed, 0 failed.", 0, "passed"),
    ("forge test", "Suite result: ok. 3 passed; 0 failed", 0, "passed"),
    ("lein test", "Ran 3 tests containing 3 assertions.\n0 failures, 0 errors.", 0, "passed"),
])
def test_test_runs(cmd: str, out: str, code: int, result: str) -> None:
    f = sh(cmd, out, code)
    assert (f.ran_tests, f.test_result) == (True, result)


@pytest.mark.parametrize("cmd", [
    "cat tests/test_a.py", "ls tests", "pytest --version", "grep pytest Makefile", "echo make test",
    "npm install", "pip install pytest", "git commit -m 'run make test'",
    "docker compose exec api ls tests", "docker compose up -d test", "docker build -t test .", "docker run --name test postgres", "docker exec app cat test",
    "just build", "task --list", "node src/test-data.js", "yarn workspace web build", "npm --prefix web install", "rails generate test", "robot --help", "bazel build //test",
])
def test_not_a_test_run(cmd: str) -> None:
    assert not sh(cmd).ran_tests


def test_same_command_with_small_changes() -> None:
    forms = [
        "make deploy", "make deploy 2>&1", "make -s deploy", "cd /work/shop && make deploy",
        "make deploy | tail -20", "make   deploy 2>/dev/null",
    ]
    assert {sh(f).clean for f in forms} == {"make deploy"}
    assert sh("cd web && make deploy").clean != "make deploy"
    assert sh("make deploy ENV=prod").clean != "make deploy"


def test_new_packages() -> None:
    assert sh("pip install tabulate").installs
    assert sh("npm i -D left-pad").installs
    assert not sh("pip install -r requirements.txt").installs
    assert not sh("npm install").installs
    assert not sh("pip install -e .").installs


def test_same_error_ignores_times_but_not_the_message() -> None:
    assert same_error("Error: port 80 in use (0.1s)", "Error: port 80 in use (0.3s)")
    assert not same_error("Error: missing file a", "Error: access denied")


@pytest.mark.parametrize(("command", "folders"), [
    ("cd /work/hub && make test", ["/work/hub"]), ("git -C /work/hub log", ["/work/hub"]), ("make -C sub test", ["sub"]), ("make test", ["."]),
    ("make a; cd /work/hub; make b", [".", "/work/hub"]),
])
def test_where_each_command_ran(command, folders) -> None:
    ran = read_shell(command, "", 0, cwd="/work/shop", root="/work/shop").ran_in
    assert [f for f in ran if f][-len(folders):] == folders


def test_the_home_folder_is_written_out() -> None:
    assert with_home("cat ~/a $HOME/b ${HOME}/c x~y", "/home/u") == "cat /home/u/a /home/u/b /home/u/c x~y"
