"""The commands of the CLI, its background service, the server on this computer, and older Kiro files."""

from __future__ import annotations

import base64
import json
import os
import platform
import plistlib
import runpy
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from cli import api, auth, local_server, main, paths, service, updater, uploader
from cli.kiro import formats
from cli.kiro.ai import read_events, run_kiro
from cli.kiro.sessions import (
    read_session,
    read_unpack_yml_mode,
    resolve_repo_for_workspace,
    session_logs,
)
from cli.store import Store
from tests.laptop import session, write

pytestmark = pytest.mark.usefixtures("home")


class Calls:
    """Takes the place of systemctl, launchctl and docker. `fail` holds words that make a call fail."""

    def __init__(self) -> None:
        self.made: list[str] = []
        self.fail: list[str] = []

    def service(self, *cmd: str) -> tuple[bool, str]:
        self.made.append(" ".join(cmd))
        return (False, "no bus") if any(f in self.made[-1] for f in self.fail) else (True, "")

    def docker(self, *args: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
        self.made.append("docker " + " ".join(args))
        bad = any(f in self.made[-1] for f in self.fail)
        return subprocess.CompletedProcess(args, int(bad), "", "it broke" if bad else "")


@pytest.fixture
def calls(monkeypatch) -> Calls:
    made = Calls()
    monkeypatch.setattr(service, "_run", made.service)
    monkeypatch.setattr(local_server, "_docker", made.docker)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    return made


# choices


@pytest.mark.parametrize(("args", "code", "says", "saved"), [
    (["ai", "off"], 0, "AI review is off", {"ai": False}),
    (["ai", "on"], 0, "AI review is on", {"ai": True}),
    (["ai", "12.5"], 0, "up to 12.5 Kiro credits", {"ai": True, "daily_credits": 12.5}),
    (["ai", "lots"], 2, "Give `on`, `off`", {}),
    (["ai", "1001"], 2, "Give `on`, `off`", {}),
    (["model"], 0, "analysis     the default model of Kiro", {}),
    (["model", "analysis"], 2, "Give the name of a model", {}),
    (["model", "analysis", "--", "-rf"], 2, "Give the name of a model", {}),
    (["model", "analysis", "claude-opus-4.5"], 0, "reviewed with claude-opus-4.5", {"analysis_model": "claude-opus-4.5"}),
    (["model", "analysis", "default"], 0, "reviewed with the default model of Kiro", {}),
    (["model", "suggestions", "claude-opus-4.5"], 0, "come from claude-opus-4.5", {"suggestion_model": "claude-opus-4.5"}),
    (["days", "30"], 0, "last 30 days", {"import_days": 30}),
    (["days", "all"], 0, "however old", {"import_days": 0}),
    (["days"], 0, "last 90 days", {}),
    (["only", "acme/shop", "acme/web"], 0, "only at acme/shop, acme/web", {"only_repos": ["acme/shop", "acme/web"], "excluded_repos": []}),
    (["only"], 0, "every repository", {}),
    (["only", "--all", "acme/shop"], 2, "not both", {}),
    (["ignore", "acme/shop"], 0, "acme/shop is ignored", {"excluded_repos": ["acme/shop"]}),
    (["ignore", "acme/shop", "--undo"], 0, "watched again", {"excluded_repos": []}),
])
def test_choices_are_kept(args, code, says, saved, capsys) -> None:
    assert main.main(args) == code
    out = "".join(capsys.readouterr())
    assert says in out and paths.load_config() == saved


@pytest.mark.parametrize("args", [["days", "0"], ["days", "soon"], ["ignore", "shop"], ["only", "a b/c"], ["nonsense"], []])
def test_wrong_words_are_refused(args) -> None:
    with pytest.raises(SystemExit) as exc:
        main.main(args)
    assert exc.value.code == 2 and paths.load_config() == {}


def test_a_dot_means_this_repository(home, repo, monkeypatch, capsys) -> None:
    monkeypatch.chdir(repo)
    assert main.main(["only", "."]) == 0 and "acme/shop" in capsys.readouterr().out
    monkeypatch.chdir(home)
    with pytest.raises(SystemExit):
        main.main(["only", "."])


def test_windows_an_interruption_and_bad_values_end_cleanly(monkeypatch, capsys) -> None:
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    assert main.main(["status"]) == 1 and "macOS and Linux" in capsys.readouterr().err
    monkeypatch.setattr(platform, "system", lambda: "Linux")

    def _stop(*_):
        raise KeyboardInterrupt
    monkeypatch.setattr(main, "cmd_status", _stop)
    assert main.main(["status"]) == 130
    assert main.main(["login", "--server", "http://example.com"]) == 2 and "https://" in capsys.readouterr().err


def test_the_program_runs_as_a_module(monkeypatch, capsys) -> None:
    monkeypatch.setattr(sys, "argv", ["unpack", "days"])
    with pytest.raises(SystemExit) as exc:
        runpy.run_module("cli", run_name="__main__")
    assert exc.value.code == 0 and "90 days" in capsys.readouterr().out


def test_check_shows_how_files_load(repo, capsys) -> None:
    assert main.main(["check", str(repo)]) == 0
    assert "✓ .kiro/steering/rules.md" in capsys.readouterr().out
    (repo / ".kiro/skills/deep/er/x").mkdir(parents=True)
    (repo / ".kiro/skills/deep/er/x/SKILL.md").write_text("---\nname: x\ndescription: d\n---\nText\n")
    assert main.main(["check", str(repo)]) == 1
    out = capsys.readouterr().out
    assert "✗ .kiro/skills/deep/er/x/SKILL.md" in out and "NEVER loads" in out and "1 with a problem" in out


def test_check_outside_a_repository(home, capsys) -> None:
    (home / "plain").mkdir()
    assert main.main(["check", str(home / "plain")]) == 0 and "No steering or skill files" in capsys.readouterr().out


# sign-in


def test_login_and_logout(server, capsys, monkeypatch) -> None:
    monkeypatch.setattr(auth, "login", lambda *a, **k: "file")
    assert main.main(["login", "--server", server.url + "/"]) == 0
    assert "private file" in capsys.readouterr().out and paths.server_url() == server.url and Store().note("signed_in") == "yes"
    assert main.main(["logout"]) == 0 and "Signed out." in capsys.readouterr().out
    assert auth.TokenStore(server.url).load() is None
    assert main.main(["logout"]) == 0 and "could not be told" in capsys.readouterr().out

    def _no(*a, **k):
        raise auth.SignedOut("turned down")
    monkeypatch.setattr(auth, "login", _no)
    assert main.main(["login"]) == 1 and "turned down" in capsys.readouterr().err


@pytest.mark.parametrize(("code", "says"), [("access_denied", "turned down"), ("expired_token", "too old"), ("authorization_pending", "expired before")])
def test_a_sign_in_that_fails_says_why(server, code, says, monkeypatch) -> None:
    server.answers = {
        "/api/v1/device/code": [(200, {"device_code": "d", "user_code": "AB-CD", "verification_uri_complete": "http://x", "interval": 1, "expires_in": 0.2})],
        "/api/v1/device/token": [(503, {}), (400, {"error": {"code": "slow_down", "message": ""}}), (400, {"error": {"code": code, "message": "too old"}})],
    }
    monkeypatch.setattr(auth.webbrowser, "open", lambda _: (_ for _ in ()).throw(RuntimeError("no display")))
    waited = []
    with pytest.raises(auth.SignedOut, match=says):
        auth.login(server.url, say=lambda _: None, sleep=lambda s: (waited.append(s), time.sleep(0.01)))
    assert waited[:3] == [1.0, 1.0, 6.0]


def test_key_store_is_used_and_a_broken_one_is_not_trusted(monkeypatch) -> None:
    class Ring:
        def __init__(self, works: bool) -> None:
            self.works, self.kept = works, {}

        def set_password(self, _, user, value):
            self.kept[user] = value if self.works else value[:5]

        def get_password(self, _, user):
            return self.kept.get(user)

        def delete_password(self, _, user):
            del self.kept[user]

    good, bad = Ring(True), Ring(False)
    store, tokens = auth.TokenStore("https://a.test"), {"access_token": "x", "refresh_token": "y", "expires_at": 1}
    monkeypatch.setattr(auth, "_keyring", lambda: good)
    assert store.save(tokens) == "key store" and store.load() == tokens and not store.file.exists()
    store.clear()
    assert store.load() is None
    store.clear()  # twice is fine
    monkeypatch.setattr(auth, "_keyring", lambda: bad)
    assert store.save(tokens) == "file" and store.file.stat().st_mode & 0o777 == 0o600


def test_a_system_without_a_key_store_uses_a_file(monkeypatch) -> None:
    import keyring
    from keyring.backends import fail, null

    monkeypatch.undo()
    for backend in (fail.Keyring(), null.Keyring()):
        monkeypatch.setattr(keyring, "get_keyring", lambda b=backend: b)
        assert auth._keyring() is None
    monkeypatch.setattr(keyring, "get_keyring", lambda: object())
    assert auth._keyring() is keyring
    monkeypatch.setattr(paths, "load_config", lambda: {"token_store": "file"})
    assert auth._keyring() is None


def test_notifications_never_stop_the_program(monkeypatch) -> None:
    seen = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **_: seen.append(cmd))
    for system in ("Darwin", "Linux"):
        monkeypatch.setattr(platform, "system", lambda s=system: s)
        auth.notify('A "title"', "text")
    assert [c[0] for c in seen] == ["osascript", "notify-send"] and seen[0][-2:] == ['A "title"', "text"], "the text is never part of the script"

    def _missing(*a, **k):
        raise FileNotFoundError
    monkeypatch.setattr(subprocess, "run", _missing)
    auth.notify("a", "b")


def test_answers_that_are_no_json_and_redirects(server) -> None:
    server.answers = {"/a": [(200, b"<html>")], "/b": [(302, b"")], "/c": [(404, b"nope")], "/d": [(200, b"")]}
    with pytest.raises(api.Unreachable):
        api.call(server.url, "GET", "/a")
    for path, status in (("/b", 302), ("/c", 404)):
        with pytest.raises(api.ApiError) as exc:
            api.call(server.url, "GET", path)
        assert exc.value.status == status
    assert api.call(server.url, "GET", "/d") is None


def test_a_damaged_result_is_set_aside(server) -> None:
    store = Store()
    store.queue_upload("sess_a", server.url, {"imported": False})
    with store.tx() as db:
        db.execute("UPDATE uploads SET body = ?", (b"broken",))
    assert uploader.send_waiting(store, server.url) == (0, "") and not server.puts()
    assert store.rows("SELECT dead, error FROM uploads")[0]["dead"] == 1


# the background loop


def test_the_loop_works_reports_and_stops(home, repo, server, monkeypatch, capsys) -> None:
    write(home, repo, session(), age=1000)
    monkeypatch.setattr(main, "POLL_SECONDS", 0.0)
    monkeypatch.setattr(main.os, "nice", lambda _: None)
    told: list[tuple] = []
    monkeypatch.setattr(auth, "notify", lambda *a: told.append(a))
    handlers = {}
    monkeypatch.setattr(signal, "signal", lambda s, f: handlers.update({s: f}))
    done = []
    worker = threading.Thread(target=lambda: done.append(main.main(["run"])))
    worker.start()

    def _until(what) -> None:
        for _ in range(400):
            if what():
                return
            time.sleep(0.02)
        raise AssertionError("it did not happen")
    _until(server.puts)
    assert main.main(["run"]) == 0 and "already running" in capsys.readouterr().out
    assert main._locked()
    handlers[signal.SIGTERM]()
    worker.join(20)
    assert done == [0] and not main._locked() and Store().note("last_sent")
    text = "".join(p.read_text() for p in (home / "state/logs").glob("*.log"))
    assert "started" in text and "stopped" in text and "Check the tests" not in text
    # A sign-in that ended is told once.
    Store().set_note("signed_in", "yes")
    for _ in range(2):
        main._note_problem(Store(), "signed_out")
    assert len(told) == 1


def test_the_loop_ends_for_an_update(server, monkeypatch) -> None:
    monkeypatch.setattr(signal, "signal", lambda *_: None)
    monkeypatch.setattr(main.os, "nice", lambda _: None)
    server.answers = {"/api/v1/cli/config": [(200, {"release": {"version": "9.9.9"}})]}
    monkeypatch.setattr(updater, "wanted", lambda *_: True)
    monkeypatch.setattr(updater, "update", lambda *_: True)
    assert main.main(["run"]) == 0
    monkeypatch.setattr(updater, "started", lambda _: True)
    assert main.main(["run"]) == 1, "the service manager starts the older version"


def test_status_shows_what_needs_attention(home, repo, server, capsys, monkeypatch, calls) -> None:
    calls.fail = ["is-active"]
    paths.save_config(ai=True, only_repos=["acme/shop"], daily_credits=5)
    store = Store()
    store.save_session("a", dir="a", state="finished", ai="waiting", repo="acme/shop")
    store.save_session("b", dir="b", state="skipped", why="repository opted out")
    store.save_session("c", dir="c", state="failed", why="NoAnswer")
    store.queue_upload("a", server.url, {"imported": False})
    with store.tx() as db:
        db.execute("UPDATE uploads SET dead = 1, error = '422 invalid'")
    (home / "kiro/sessions/cli").mkdir(parents=True)
    (home / "kiro/sessions/cli/x.jsonl").write_text("{}")
    assert main.main(["status"]) == 0
    out = capsys.readouterr().out
    for part in ("Only         acme/shop", "0.00 of 5 Kiro credits", "1 sessions wait for AI", "Skipped      1: repository opted out", "Failed       1 sessions: NoAnswer",
                 "Not accepted a: 422 invalid", "not running: run `unpack start`", "1 sessions of the older Kiro CLI"):
        assert part in out, out


@pytest.mark.parametrize(("own", "stopped", "says"), [
    (True, False, ", on this computer"), (True, True, ", not running: run `unpack server start`"), (False, False, ""),
])
def test_status_says_where_the_server_is(home, capsys, monkeypatch, calls, own, stopped, says) -> None:
    monkeypatch.setattr(local_server, "exists", lambda: True)
    monkeypatch.setattr(local_server, "running", lambda: not stopped)
    monkeypatch.setattr(local_server, "url", lambda: main.paths.server_url() if own else "http://localhost:1")
    main.main(["status"])
    line = next(x for x in capsys.readouterr().out.splitlines() if x.startswith("  Server"))
    assert line == f"  Server       {main.paths.server_url()}{says}"


def test_a_program_that_fails_is_not_taken_for_a_success() -> None:
    assert service._run("true") == (True, "")
    assert service._run("sh", "-c", "echo no bus >&2; exit 1") == (False, "no bus")
    assert service._run("/no/such/program")[0] is False


KIRO_OFFERS = {"auto": 1.0, "big": 2.2, "small": 0.4}


@pytest.fixture
def keyboard(monkeypatch):
    """What a person types in the terminal."""
    import builtins
    import io

    real = builtins.open

    def _type(text: str) -> list[int]:
        opened: list[int] = []

        def _open(name, *a, **k):
            if name != "/dev/tty":
                return real(name, *a, **k)
            opened.append(1)
            return io.StringIO(text)

        monkeypatch.setattr(builtins, "open", _open)
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
        return opened
    monkeypatch.setattr("cli.harness.offered_models", lambda: KIRO_OFFERS)
    return _type


@pytest.mark.parametrize(("typed", "want"), [
    ("1\n2\n3\n", {"analysis_model": "big", "suggestion_model": "small"}), ("\n\n\n", {}), ("", {}),
    ("Kiro\nsmall\n\n", {"analysis_model": "small"}), ("9\n1\n0\nopus\n2\n1\n", {"analysis_model": "big", "suggestion_model": "auto"}),
])
def test_setup_asks_once_for_the_harness_and_the_models(server, calls, capsys, keyboard, typed, want) -> None:
    before = paths.load_config()
    asked = keyboard(typed)
    server.answers = {"/api/v1/cli/config": [(200, {"ai": True})]}
    assert main.main(["setup", "--server", server.url, "--this-computer"]) == 0
    out = capsys.readouterr().out
    assert out.index("Which agentic harness") < out.index("Which model should review") < out.index("Which model should write")
    assert "2  Claude Code  (in progress)" in out and out.count("0.4x credits") == 1
    assert paths.load_config() == before | {"harness": "kiro"} | want
    assert main.main(["setup", "--server", server.url]) == 0 and asked == [1], "an update doesn't ask again"


@pytest.mark.parametrize(("typed", "says"), [("2\n", "still in progress"), ("claude code\n", "still in progress"), ("3\n", "is planned")])
def test_setup_stops_where_the_harness_is_not_supported(server, calls, capsys, keyboard, typed, says) -> None:
    before = paths.load_config()
    keyboard(typed)
    assert main.main(["setup", "--server", server.url]) == 3
    out = capsys.readouterr().out
    assert says in out and "was not installed" in out and "Which model" not in out and "is ready" not in out
    assert paths.load_config() == before
    assert main.main(["setup", "--server", server.url, "--harness", "claude-code"]) == 3


def test_a_server_elsewhere_chooses_the_model_for_fixes(server, calls, capsys, keyboard) -> None:
    keyboard("1\n2\n")
    server.answers = {"/api/v1/cli/config": [(200, {"ai": True})]}
    assert main.main(["setup", "--server", server.url]) == 0
    out = capsys.readouterr().out
    assert "should review" in out and "should write" not in out


def test_without_a_list_of_models_the_default_is_used(server, calls, capsys, keyboard, monkeypatch) -> None:
    monkeypatch.setattr("cli.harness.offered_models", dict)
    keyboard("1\n")
    server.answers = {"/api/v1/cli/config": [(200, {"ai": True})]}
    assert main.main(["setup", "--server", server.url]) == 0
    assert "uses the default AI model of Kiro" in capsys.readouterr().out and "analysis_model" not in paths.load_config()


@pytest.mark.parametrize("more", [[], ["--harness", "kiro"]])
def test_without_a_terminal_or_with_the_option_nothing_is_asked(server, calls, capsys, keyboard, more) -> None:
    if more:
        assert keyboard("2\n") == []
    server.answers = {"/api/v1/cli/config": [(200, {"ai": True})]}
    assert main.main(["setup", "--server", server.url, *more]) == 0
    assert "Which" not in capsys.readouterr().out and paths.load_config()["harness"] == "kiro"


def test_setup_start_and_stop(server, calls, capsys, monkeypatch) -> None:
    monkeypatch.setattr(main, "kiro_binary", lambda: None)
    server.answers = {"/api/v1/cli/config": [(200, {"ai": True})]}
    assert main.main(["setup", "--server", server.url]) == 0, "an update keeps the sign-in"
    out = capsys.readouterr().out
    assert "Kiro was not found" in out and "runs in the background" in out
    assert main.main(["stop"]) == 0 and "Stopped." in capsys.readouterr().out
    assert main.main(["stop"]) == 0 and "not running" in capsys.readouterr().out


def test_a_failed_start_is_not_called_ready(server, calls, capsys, monkeypatch) -> None:
    server.answers = {"/api/v1/cli/config": [(200, {"ai": True})]}
    calls.fail = ["enable", "bootstrap"]
    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    monkeypatch.setattr(service.time, "sleep", lambda _: None)
    assert main.main(["start"]) == 1 and "no bus" in capsys.readouterr().out
    assert main.main(["setup", "--server", server.url]) == 0
    out = capsys.readouterr().out
    assert "no bus" in out and "is ready" not in out


def test_without_a_service_manager_it_runs_until_it_is_stopped(server, calls, capsys, monkeypatch, tmp_path) -> None:
    """The stand-in for `unpack run` takes the lock as the real one does."""
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    calls.fail = ["enable"]
    monkeypatch.setattr(time, "sleep", lambda s: threading.Event().wait(s))  # this one waits for a real program
    lock = paths.state_dir() / "watch.lock"
    stand_in = f"import fcntl, time; f = open({str(lock)!r}, 'a'); fcntl.flock(f, fcntl.LOCK_EX); time.sleep(60)"
    monkeypatch.setattr(service, "command", lambda: [sys.executable, "-c", stand_in])
    server.answers = {"/api/v1/cli/config": [(200, {"ai": True})]}
    try:
        assert main.main(["setup", "--server", server.url]) == 0
        out = capsys.readouterr().out
        assert "is ready" in out and "After a restart of the computer, run: unpack start" in out and main._locked()
        assert main.main(["start"]) == 0 and main._locked(), "a second start replaces the first"
    finally:
        assert main.main(["stop"]) == 0
    assert "Stopped." in capsys.readouterr().out and not main._locked()
    assert main.main(["stop"]) == 0 and "not running" in capsys.readouterr().out


def test_a_number_that_now_belongs_to_another_program_is_left_alone(home) -> None:
    other = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        paths.state_dir().mkdir(exist_ok=True)
        (paths.state_dir() / "background.pid").write_text(str(other.pid))
        assert not service.stop_without_manager() or platform.system() != "Linux"
        assert other.poll() is None or platform.system() != "Linux"
    finally:
        other.kill()


@pytest.mark.parametrize(("more", "says"), [([], "every repository you use Kiro in"), (["--only", "acme/shop"], "looks at acme/shop.")])
def test_setup_ends_with_what_it_looks_at_and_how_to_change_it(server, calls, capsys, more, says) -> None:
    server.answers = {"/api/v1/cli/config": [(200, {"ai": True})]}
    assert main.main(["setup", "--server", server.url, *more]) == 0
    out = capsys.readouterr().out
    assert says in out and server.url in out and all(f"unpack {c}" in out for c in ("status", "only --all", "stop", "start", "uninstall"))


def test_uninstall_asks_first(home, server, calls, monkeypatch, capsys) -> None:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda _: "n")
    Store().queue_upload("a", server.url, {"imported": False})
    assert main.main(["uninstall"]) == 1
    out = capsys.readouterr().out
    assert "1 sessions were analysed but not sent" in out and "Nothing was removed" in out and paths.load_config()
    monkeypatch.setattr("builtins.input", lambda _: "Yes")
    link = home / ".local/bin/unpack"
    for p in (link, updater.link_path()):
        p.parent.mkdir(parents=True, exist_ok=True)
    updater.link_path().write_text("")
    link.symlink_to(updater.link_path())
    assert main.main(["uninstall", "--keep-data"]) == 0
    assert paths.load_config() and not link.is_symlink() and not updater.home().exists()
    paths.state_dir().mkdir(exist_ok=True)


# the background service


@pytest.mark.parametrize("system", ["Linux", "Darwin"])
def test_service_is_written_started_and_removed(home, monkeypatch, calls, system) -> None:
    monkeypatch.setattr(platform, "system", lambda: system)
    old = home / service.OLD[system]
    old.parent.mkdir(parents=True)
    old.write_text("old")
    assert service.install() == (True, "") and not old.exists()
    path = service.service_path()
    assert path is not None
    if system == "Darwin":
        made = plistlib.loads(path.read_bytes())
        assert made["ProgramArguments"][-1] == "run" and made["KeepAlive"] and made["EnvironmentVariables"]["UNPACK_STATE_DIR"] == str(home / "state")
    else:
        assert "Restart=always" in path.read_text() and "systemctl --user restart unpack.service" in calls.made
    assert service.running() and service.remove() and not path.exists() and not service.remove()


def test_a_system_without_services(monkeypatch, calls) -> None:
    monkeypatch.setattr(platform, "system", lambda: "FreeBSD")
    ok, note = service.install()
    assert not ok and "unpack run" in note and not service.running() and not service.remove()


# the server on this computer


@pytest.fixture
def local(home, calls, monkeypatch) -> Calls:
    monkeypatch.setattr(local_server, "answers", lambda timeout=2: True)
    calls.fail = ["volume inspect"]
    local_server.configure(8000)
    calls.fail, calls.made = [], []
    return calls


def test_settings_are_written_once_and_the_keys_stay(home, local) -> None:
    before = local_server.settings()
    assert before["UNPACK_BASE_URL"] == "http://localhost:8000" and len(before["SESSION_SECRET"]) == 64
    assert (local_server.home() / ".env").stat().st_mode & 0o777 == 0o600
    local_server.configure(8000)
    assert local_server.settings() == before
    local_server.configure(9000)
    assert local_server.settings() == before | {"UNPACK_BASE_URL": "http://localhost:9000"} and local_server.url().endswith("9000")


def test_a_database_without_its_keys_is_not_touched(calls) -> None:
    with pytest.raises(SystemExit, match="keys are gone"):
        local_server.configure(8000)
    assert not local_server.exists() and calls.made == ["docker volume inspect unpack-local-db"]


def test_database_starts_only_on_this_computer(local) -> None:
    local.fail = ["container inspect"]
    local_server.start_database()
    run = next(c for c in local.made if c.startswith("docker run"))
    assert "-p 127.0.0.1:" in run and local_server.settings()["DATABASE_URL"].split(":")[2].split("@")[0] in run
    local.made, local.fail = [], []
    local_server.start_database()
    assert "docker start unpack-local-db" in local.made and not [c for c in local.made if c.startswith("docker run")]
    local.fail = ["docker start"]
    with pytest.raises(SystemExit, match="could not start: it broke"):
        local_server.start_database()
    local.fail = ["pg_isready"]
    with pytest.raises(SystemExit, match="within a minute"):
        local_server.start_database()


def test_server_command(local, capsys, monkeypatch) -> None:
    assert main.main(["server"]) == 0 and "running at http://localhost:8000" in capsys.readouterr().out
    assert main.main(["server", "restart"]) == 0
    assert "docker stop unpack-local-db" not in local.made
    assert main.main(["server", "stop"]) == 0 and "docker stop unpack-local-db" in local.made
    local.fail = ["docker info"]
    assert main.main(["server", "start"]) == 1 and "Start Docker first" in capsys.readouterr().err
    local.fail = []
    monkeypatch.setattr(local_server, "answers", lambda timeout=2: False)
    with pytest.raises(SystemExit, match="did not start"):
        local_server.start()


def test_without_a_service_manager_the_programs_run_by_themselves(local, monkeypatch) -> None:
    local.fail = ["enable", "bootstrap", "is-active", "launchctl print"]
    app = local_server.home() / "app"
    app.mkdir()
    job = service.Job("dev.unpack.server", "unpack-server.service", "x", (sys.executable, "-c", f"import time; time.sleep(60)  # {local_server.home()}"), str(app),
                      str(local_server.home() / "logs/x.log"))
    monkeypatch.setattr(local_server, "jobs", lambda: (job,))
    local_server.start()
    end = time.monotonic() + 5
    while not (pid := local_server._alive(job)) and time.monotonic() < end:
        pass  # for some milliseconds after its start, Linux shows a program without its command line
    assert pid and local_server.running()
    monkeypatch.setattr(time, "sleep", lambda _, wait=threading.Event().wait: wait(0.05))
    local_server.stop()
    assert local_server._alive(job) is None and not local_server.running()
    local_server._pid_file(job).write_text(str(os.getpid()))
    assert local_server._alive(job) is None, "the number may belong to another program by now"


def test_set_up_steps_of_the_install_script(local, monkeypatch) -> None:
    done = []
    for name in ("start_database", "migrate", "start", "stop"):
        monkeypatch.setattr(local_server, name, lambda n=name: done.append(n))
    for step in ("configure", "stop", "start"):
        monkeypatch.setattr(sys, "argv", ["x", step, "--port", "8000"])
        local_server.main()
    assert done == ["stop", "start_database", "migrate", "start"]


def test_a_failed_migration_is_shown(local, monkeypatch) -> None:
    seen = {}

    def _run(cmd, **kw):
        seen.update(kw["env"])
        return subprocess.CompletedProcess(cmd, 1, "", "no such column")
    monkeypatch.setenv("DATABASE_URL", "postgresql://elsewhere")
    monkeypatch.setattr(subprocess, "run", _run)
    with pytest.raises(SystemExit, match="no such column"):
        local_server.migrate()
    assert "DATABASE_URL" not in seen


def test_whether_the_server_answers(server, monkeypatch) -> None:
    monkeypatch.setattr(local_server, "url", lambda: server.url)
    assert local_server.answers()
    server.answers = {"/readyz": [(503, {})]}
    assert not local_server.answers()
    assert local_server.command("status") == 1, "there is none on this computer"


# Kiro


def test_kiro_answers_are_read_and_errors_named(tmp_path) -> None:
    lines = ["noise", "[]", json.dumps({"type": "runStarted", "data": {"sessionId": "sess-12345678"}}),
             json.dumps({"type": "x", "data": {"meteringUsage": [{"value": 0.5}, {"value": "?"}, 3]}}), json.dumps({"type": "runFinished", "data": {"finalText": "{}"}})]
    assert read_events("\n".join(lines)) == ("{}", 0.5, "sess-12345678", "")
    kiro = tmp_path / "kiro"
    kiro.write_text(f"#!/bin/sh\nif [ \"$4\" != \"--trust-workspace\" ]; then echo \"$@\" >> {tmp_path}/deleted; exit; fi\ncat <<'E'\n" + "\n".join(lines) + "\nE\n")
    kiro.chmod(0o755)
    assert run_kiro(str(kiro), "hi", "m", 10) == ("{}", 0.5, "", True)
    assert "--delete-session sess-12345678" in (tmp_path / "deleted").read_text()
    kiro.write_text("#!/bin/sh\necho '\x1b[31mnot signed in' >&2; exit 1\n")
    assert run_kiro(str(kiro), "hi", "m", 10) == ("", 0.0, "not signed in", False)
    kiro.write_text(f"#!/bin/sh\necho '{lines[2]}'\nexec sleep 20\n")
    assert run_kiro(str(kiro), "hi", "m", 0.5) == ("", 0.0, "timed out", True)
    assert "could not start" in run_kiro(str(tmp_path / "none"), "hi", "m", 1)[2]


def test_sessions_that_cannot_be_read_are_left_alone(home, repo) -> None:
    assert session_logs() == []
    folder = write(home, repo, session())
    (home / "kiro/sessions/k1/sess_empty").mkdir()
    (home / "kiro/sessions/k1/other").mkdir()
    assert [f for f, _, _ in session_logs()] == [folder]
    with (folder / "messages.jsonl").open("a") as fh:
        fh.write('{"half": ')
    (folder / "sub-executions").mkdir()
    (folder / "sub-executions/s1.jsonl").write_text('{"a": 1}\n\n')
    read = read_session(folder)
    assert read is not None and len(read[1]) == len(session().lines) and read[2] == {"s1": ['{"a": 1}']}
    for text in ("[]", "{"):
        (folder / "session.json").write_text(text)
        assert read_session(folder) is None


def test_repository_of_a_workspace_and_its_capture_mode(home, repo) -> None:
    assert resolve_repo_for_workspace([str(home / "gone"), str(home), str(repo / "Makefile")])[0] == repo
    assert resolve_repo_for_workspace([str(home)]) == (None, None)
    assert read_unpack_yml_mode(repo) is None
    for text, want in (("# c\ncapture: Metadata  # numbers only\n", "metadata"), ('capture: "off"\n', "off"), ("'capture' : 'full'", "full"), ("capture: metadata", "metadata"),
                       ("capture: off # x", "off"), ("capture: false\n", "off"), ("capture:\n", "off"), ("capture: numbers\n", "off")):
        (repo / ".unpack.yml").write_text(text)
        assert read_unpack_yml_mode(repo) == want, text
    (repo / ".unpack.yml").write_text("other: 1\n")
    assert read_unpack_yml_mode(repo) is None


@pytest.mark.parametrize("place", [".config", "Library/Application Support"])
def test_older_files_are_described_without_their_contents(home, capsys, place) -> None:
    ide = home / place / "Kiro/User/globalStorage/kiro.kiroagent/abc123"
    ide.mkdir(parents=True)
    (ide / "chat.json").write_text(json.dumps({"type": "chat", "messages": [{"role": "user", "text": "private words"}], "0123456789": 1}))
    (ide / "lines.jsonl").write_text('{"kind": "tool"}\nprivate words\n')
    db = home / (".local/share" if place == ".config" else place) / "kiro-cli/data.sqlite3"
    db.parent.mkdir(parents=True)
    with sqlite3.connect(db) as con:
        con.execute("CREATE TABLE conversations_v2 (key TEXT, value TEXT)")
        con.execute("INSERT INTO conversations_v2 VALUES ('/home/private', ?)", (json.dumps({"history": [{"role": "assistant"}]}),))
        con.execute("INSERT INTO conversations_v2 VALUES ('b', '{broken')")
    assert "older Kiro IDE" in formats.found()
    assert main.main(["formats"]) == 0
    out = capsys.readouterr().out
    assert "private" not in out and "abc123" not in out and "0123456789" not in out
    for part in ("type: 'chat' x1", "messages[].role: 'user' x1", "conversations_v2, 2 rows", "value.history[].role: 'assistant' x1", "<id>: number x1"):
        assert part in out, out
    db.write_bytes(b"no database" * 200)
    assert main.main(["formats"]) == 0 and "could not be read" in capsys.readouterr().out


# releases


def _release(monkeypatch, capsys, *args: str) -> str:
    monkeypatch.setattr(sys, "argv", ["release.py", *args])
    runpy.run_path(str(Path(__file__).parents[1] / "packaging/release.py"), run_name="__main__")
    return capsys.readouterr().out


def test_a_release_is_signed_and_can_be_stopped(tmp_path, monkeypatch, capsys) -> None:
    key, wheel = tmp_path / "key", tmp_path / "unpack_cli-1.2.3-py3-none-any.whl"
    wheel.write_bytes(b"wheel")
    public = _release(monkeypatch, capsys, "keygen", str(key)).split()[-1]
    assert key.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        _release(monkeypatch, capsys, "keygen", str(key))
    out = _release(monkeypatch, capsys, "sign", str(key), str(wheel), "--percent", "10")
    made = json.loads(out)
    monkeypatch.setattr(updater, "RELEASE_KEY", public)
    assert made["rollout_pct"] == 10 and updater.signature_ok(made) and not updater.signature_ok(made | {"version": "1.2.4"})
    (tmp_path / "r.json").write_text(out)
    _release(monkeypatch, capsys, "stop", str(tmp_path / "r.json"))
    assert json.loads((tmp_path / "r.json").read_text())["stopped"]
    with pytest.raises(SystemExit):
        _release(monkeypatch, capsys, "sign", str(key), str(key))


def test_the_cli_holds_a_whole_release_key_and_takes_no_other(tmp_path, monkeypatch, capsys) -> None:
    assert len(base64.b64decode(updater.RELEASE_KEY, validate=True)) == 32, "a mistyped key would turn updates off without a word"
    key, wheel = tmp_path / "key", tmp_path / "unpack_cli-1.2.3-py3-none-any.whl"
    wheel.write_bytes(b"wheel")
    _release(monkeypatch, capsys, "keygen", str(key))
    assert not updater.signature_ok(json.loads(_release(monkeypatch, capsys, "sign", str(key), str(wheel))))


def test_release_notes_come_from_the_changelog() -> None:
    notes = runpy.run_path(str(Path(__file__).parents[1] / "packaging/notes.py"))["notes"]
    log = "# Changelog\n\n## 1.10.0\n\n- New\n\n## 1.1.0\n\n- One thing\n  on two lines\n- [Docs](docs/a.md), [site](https://x.dev)\n\n## 1.0.0\n\n- Old\n"
    text = notes("1.1.0", log)
    assert text.startswith("- One thing on two lines\n- [Docs](https://github.com/unpack-labs/unpack/blob/v1.1.0/docs/a.md), [site](https://x.dev)\n\n")
    assert "New" not in text and "Old" not in text
    with pytest.raises(SystemExit, match="says nothing about 1.1"):
        notes("1.1", log)
    assert notes(main.__version__, (Path(__file__).parents[1] / "CHANGELOG.md").read_text()), "the version of today can be released"
