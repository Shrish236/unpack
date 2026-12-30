"""The CLI: watching, queueing, sign-in, AI limits and updates."""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import os
import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import pytest

from cli import api, auth, main, paths, service, updater, uploader
from cli.kiro.ai import KiroAI, daily_limit
from cli.runner import Runner
from cli.store import Store
from tests.kiro_log import Log
from tests.laptop import SECRET, session, write
from unpack_core.ai import AIUnavailable

pytestmark = pytest.mark.usefixtures("home")
OFF = {"ai": False}


def test_session_is_followed_checked_and_sent_without_secrets(home, repo, server) -> None:
    store = Store()
    folder = write(home, repo, session())
    run = Runner(store, server=server.url, settings=OFF)
    assert run.tick() == 1 and run.tick() == 0  # nothing new, nothing done
    assert store.session("sess_1")["state"] == "open"
    os.utime(folder / "messages.jsonl", (time.time() - 1000,) * 2)
    assert run.tick() == 1 and store.session("sess_1")["state"] == "finished"
    assert uploader.send_waiting(store, server.url) == (1, "")
    [(_, path, head, body)] = server.puts()
    assert path == "/api/v1/sessions/sess_1" and head["Authorization"] == "Bearer a1"
    assert body["finished"] and [f["type"] for f in body["findings"]] == ["rule_broken"] and body["commands"]["make"] == ["test"]
    text = json.dumps(body)
    assert SECRET not in text and "blue-kettle" not in text and "ana:tok" not in text
    db = b"".join(p.read_bytes() for p in (home / "state").glob("unpack.db*"))
    assert SECRET.encode() not in db


def test_resumed_session_is_sent_again(home, repo, server) -> None:
    store = Store()
    log = session()
    write(home, repo, log, age=1000)
    run = Runner(store, server=server.url, settings=OFF)
    run.tick()
    uploader.send_waiting(store, server.url)
    write(home, repo, log.user("And now?").say("Done.").end())
    run.tick()
    uploader.send_waiting(store, server.url)
    first, second = (p[3] for p in server.puts())
    assert second["revision"] > first["revision"] and not second["finished"]


@pytest.mark.parametrize("how", ["ignore", "yml", "server"])
def test_a_repo_that_opted_out_sends_nothing(home, repo, server, how) -> None:
    store = Store()
    write(home, repo, session(), age=1000)
    settings = dict(OFF)
    if how == "yml":
        (repo / ".unpack.yml").write_text("capture: off\n")
    elif how == "server":
        settings["excluded_repos"] = ["Acme/Shop"]
    else:
        Runner(store, server=server.url, settings=OFF).tick()
        assert main.main(["ignore", "acme/shop"]) == 0
        settings["excluded_repos"] = paths.load_config()["excluded_repos"]
        write(home, repo, session().user("more").say("ok").end())
    Runner(store, server=server.url, settings=settings).tick()
    assert uploader.send_waiting(store, server.url) == (0, "") and server.puts() == []


def test_metadata_mode_sends_no_text(home, repo, server) -> None:
    (repo / ".unpack.yml").write_text("capture: metadata\n")
    store = Store()
    store.set_note("first_run", "1")
    write(home, repo, session(), age=1000)
    Runner(store, server=server.url, settings=OFF).tick()
    uploader.send_waiting(store, server.url)
    body = server.puts()[0][3]
    text = json.dumps(body)
    assert body["guidance"] is None and body["findings"][0]["type"] == "rule_broken"
    for word in ("Check the tests", "pytest", "3 passed", "make test"):
        assert word not in text


def test_sessions_outside_a_repository_count_too(home, repo, monkeypatch) -> None:
    store = Store()
    monkeypatch.setenv("HOME", str(home / "me"))
    work = home / "me" / "all my work"
    for name in ("shop", "blog"):
        (work / name).mkdir(parents=True)
        subprocess.run(["git", "init", "-q"], cwd=work / name, check=True)
        subprocess.run(["git", "remote", "add", "origin", f"https://github.com/acme/{name}.git"], cwd=work / name, check=True)
    (home / "me" / "my notes").mkdir()

    def _worked_on(*paths: str) -> Log:
        log = Log().user("Go")
        for p in paths:
            log.sh(f"cat '{p}'", "ok")
        return log.say("Done.").end()

    write(home, work, _worked_on(f"{work}/shop/a.py", f"{work}/blog/a.md", f"{work}/blog/b.md"), "sess_parent", 1000)
    write(home, work, _worked_on("shop/a.py"), "sess_relative", 1000)
    write(home, home / "me", _worked_on(f"{work}/shop/src/x/y/z.py"), "sess_home", 1000)
    write(home, home / "me", session(), "sess_home_chat", 1000)
    write(home, home / "me" / "my notes", session(), "sess_plain", 1000)
    write(home, home / "me" / "deleted", session(), "sess_gone", 1000)
    write(home, work / "shop" / "old" / "part", session(), "sess_gone_inside", 1000)
    write(home, home / "state/eval-stage", session(), "sess_own", 1000)
    Runner(store, server="http://localhost:1", settings=OFF).tick()
    rows = {r["id"]: (r["state"], r["repo"]) for r in store.rows("SELECT id, state, repo FROM sessions")}
    assert rows == {
        "sess_parent": ("finished", "acme/blog"), "sess_relative": ("finished", "acme/shop"), "sess_home": ("finished", "acme/shop"),
        "sess_home_chat": ("finished", "local/no-project"), "sess_plain": ("finished", "local/my-notes"),
        "sess_gone": ("finished", "local/deleted"), "sess_gone_inside": ("finished", "acme/shop"), "sess_own": ("skipped", ""),
    }


def test_how_far_back(home, repo, server, capsys) -> None:
    store = Store()
    write(home, repo, session(), "sess_new", age=5 * 86400)
    write(home, repo, session(), "sess_old", age=200 * 86400)
    assert main.main(["sync"]) == 0 and _states(store) == {"sess_new": "finished"}
    main.main(["status"])
    assert "Too old      1 from before the last 90 days" in capsys.readouterr().out
    assert main.main(["days", "all"]) == 0 and main.main(["sync"]) == 0
    assert set(_states(store)) == {"sess_new", "sess_old"}
    with pytest.raises(SystemExit):
        main.main(["days", "0"])


def test_the_shape_of_old_files_shows_no_contents(home, monkeypatch, capsys) -> None:
    import sqlite3

    from cli.kiro import formats

    monkeypatch.setenv("HOME", str(home))
    ide = home / ".config/Kiro/User/globalStorage/kiro.kiroagent/private-hash"
    ide.mkdir(parents=True)
    (ide / "secret-name").write_text(json.dumps({"type": "chat", "role": SECRET, "/Users/me/secret.py": 1, "chat": [{"content": SECRET}]}))
    db = home / ".local/share/kiro-cli/data.sqlite3"
    db.parent.mkdir(parents=True)
    with sqlite3.connect(db) as con:
        con.execute("CREATE TABLE conversations_v2 (key TEXT, value TEXT)")
        con.execute("INSERT INTO conversations_v2 VALUES (?, ?)", ("/Users/me/secret", json.dumps({"history": [{"user": SECRET}]})))
    assert formats.show() == 0
    out = capsys.readouterr().out
    assert "type: 'chat' x1" in out and "chat[].content: text x1" in out and "value.history[].user: text x1" in out
    assert SECRET not in out and "secret" not in out and "private" not in out and "/Users" not in out


def test_one_broken_session_does_not_stop_the_rest(home, repo, monkeypatch) -> None:
    store = Store()
    write(home, repo, session(), "sess_bad", 1000)
    write(home, repo, session(), "sess_good", 1100)
    real = Runner.process
    monkeypatch.setattr(Runner, "process", lambda s, f, *a: 1 / 0 if f.name == "sess_bad" else real(s, f, *a))
    Runner(store, server="x", settings=OFF).tick()
    assert (store.session("sess_bad")["state"], store.session("sess_good")["state"]) == ("failed", "finished")


def test_old_sessions_are_imported_with_the_rules_of_their_time(home, repo, server) -> None:
    store = Store()
    log = session()
    log.meta["createdAt"] = "2020-01-01T00:00:00Z"  # before the first commit: nobody knows which rules applied
    write(home, repo, log, "sess_old", 80 * 86400)
    write(home, repo, session(), "sess_ancient", 100 * 86400)
    Runner(store, server=server.url, settings=OFF).tick()
    uploader.send_waiting(store, server.url)
    [put] = server.puts()
    assert put[3]["imported"] and put[3]["guidance"] is None and put[3]["findings"] == []


def _queue(store: Store, url: str, *names: str) -> None:
    for n in names:
        store.queue_upload(n, url, {"imported": False, "n": n})
        time.sleep(0.002)


def _due(store: Store) -> None:
    with store.tx() as db:
        db.execute("UPDATE uploads SET next_try = 0")


def test_upload_waits_for_the_network_and_loses_nothing(home, server) -> None:
    store = Store()
    dead = "http://127.0.0.1:9"
    auth.TokenStore(dead).save({"access_token": "a", "refresh_token": "r", "expires_at": time.time() + 999})
    _queue(store, dead, "s1")
    assert uploader.send_waiting(store, dead) == (0, "unreachable")
    assert uploader.send_waiting(store, dead) == (0, "")  # waits before trying again
    row = Store().rows("SELECT * FROM uploads")[0]  # a restart finds it again
    assert row["tries"] == 1 and row["next_try"] > time.time()


def test_server_faults_refusals_and_order(home, server) -> None:
    store = Store()
    _queue(store, server.url, "good1", "faulty", "refused")
    server.answers = {"/api/v1/sessions/refused": [(422, {"error": {"code": "invalid", "message": "no"}})],
                      "/api/v1/sessions/faulty": [(503, {})]}
    for _ in range(4):
        uploader.send_waiting(store, server.url)
        _due(store)
    left = {r["session_id"]: r["dead"] for r in store.rows("SELECT * FROM uploads")}
    assert left == {"faulty": 0, "refused": 1}  # refused is kept but not repeated; faulty held nobody up for ever
    server.answers = {}
    assert uploader.send_waiting(store, server.url) == (1, "")


def test_too_old_and_slow_server(home, server, monkeypatch) -> None:
    store = Store()
    _queue(store, server.url, "s1", "s2")
    server.answers = {"/api/v1/sessions": [(426, {"error": {"code": "cli_too_old", "message": "x"}})]}
    assert uploader.send_waiting(store, server.url) == (0, "cli_too_old") and len(server.puts()) == 1
    server.answers, server.delay = {}, 0.5
    with pytest.raises(api.Unreachable):
        api.call(server.url, "GET", "/x", timeout=0.1)


def test_result_queued_while_sending_is_kept(home, server, monkeypatch) -> None:
    store = Store()
    _queue(store, server.url, "s1")
    monkeypatch.setattr(auth, "authed", lambda *a, **k: _queue(store, server.url, "s1"))
    assert uploader.send_waiting(store, server.url) == (1, "")
    assert len(store.rows("SELECT * FROM uploads")) == 1


def test_full_disk_keeps_the_queue(home, repo, server, monkeypatch) -> None:
    import sqlite3

    store = Store()
    _queue(store, server.url, "s1")
    write(home, repo, session(), age=1000)

    def _full(*a, **k):
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(store, "queue_upload", _full)
    Runner(store, server=server.url, settings=OFF).tick()
    assert store.session("sess_1")["state"] == "failed" and len(store.rows("SELECT * FROM uploads")) == 1


def test_a_full_list_pauses_and_goes_on_when_there_is_room(home, repo, server, monkeypatch, capsys) -> None:
    store = Store()
    _queue(store, server.url, "waits")
    size = store.rows("SELECT length(body) AS n FROM uploads")[0]["n"]
    monkeypatch.setattr("cli.store.MAX_WAITING_BYTES", size)
    write(home, repo, session(), age=1000)
    run = Runner(store, server=server.url, settings=OFF)
    assert run.tick() == 0 and store.session("sess_1") is None
    main.main(["status"])
    assert "The list is full" in capsys.readouterr().out
    assert [r["session_id"] for r in store.rows("SELECT * FROM uploads")] == ["waits"], "nothing that waits is thrown away"
    assert uploader.send_waiting(store, server.url) == (1, "")
    assert run.tick() == 1 and store.session("sess_1")["state"] == "finished"
    main.main(["status"])
    assert "The list is full" in capsys.readouterr().out, "one big result may pass the limit, but no second one comes on top"


def test_a_full_list_stops_in_the_middle_and_sync_sends_and_goes_on(home, repo, server, monkeypatch, capsys) -> None:
    monkeypatch.setattr("cli.store.MAX_WAITING_BYTES", 1)
    for n in range(3):
        write(home, repo, session(), f"sess_{n}", age=1000 + n)
    store = Store()
    assert Runner(store, server=server.url, settings=OFF).tick() == 1
    assert main.main(["sync"]) == 0 and "sent 3." in capsys.readouterr().out
    assert len([p for p in server.puts() if "/sessions/" in p[1]]) == 3


def test_a_full_list_asks_no_ai(home, repo, server, monkeypatch) -> None:
    _fake_kiro(home, ANSWER)
    store = Store()
    write(home, repo, session(), age=1000)
    Runner(store, server=server.url, settings={}).process(home / "kiro/sessions/k1/sess_1", 1, time.time() - 1000, later=True)
    assert store.session("sess_1")["ai"] == "waiting"
    monkeypatch.setattr("cli.store.MAX_WAITING_BYTES", 1)
    Runner(store, server=server.url, settings={}).tick()
    assert store.session("sess_1")["ai"] == "waiting" and not (home / "asked").exists()


def test_a_refused_result_takes_no_space(home, server) -> None:
    store = Store()
    _queue(store, server.url, "refused")
    server.answers = {"/api/v1/sessions": [(422, {"error": {"code": "invalid", "message": "no"}})]}
    uploader.send_waiting(store, server.url)
    [row] = store.rows("SELECT dead, length(body) AS n, error FROM uploads")
    assert (row["dead"], row["n"]) == (1, 0) and "invalid" in row["error"]


def test_credits_are_reported_when_they_change(home, server) -> None:
    store, today = Store(), date.today().isoformat()
    server.answers = {"/api/v1/credits": [(404, {}), (204, b"")]}
    uploader.send_credits(store, server.url)  # an older server doesn't know this
    for _ in range(2):
        uploader.send_credits(store, server.url)
    assert [x[3] for x in server.seen] == [{"days": {}}] * 2, "told once, also when nothing was used"
    store.settle(store.reserve(10, 1), 0.25)
    with store.tx() as db:
        db.execute("INSERT INTO ai_spend (day, credits, open, at) VALUES ('2020-01-01', 9, 0, 0)")
    uploader.send_credits(store, server.url)
    assert server.seen[-1][3] == {"days": {today: 0.25}}


# sign-in


def _tokens(n: str) -> dict:
    return {"access_token": f"a{n}", "refresh_token": f"r{n}", "expires_in": 3600}


def test_refused_token_is_refreshed_once_by_parallel_callers(home, server) -> None:
    server.answers = {"/api/v1/token/refresh": [(200, _tokens("2"))]}
    out: list[str] = []
    threads = [threading.Thread(target=lambda: out.append(auth.access_token(server.url, rejected="a1"))) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert out == ["a2"] * 6 and len(server.seen) == 1
    mode = (home / "state/sign-in.json").stat().st_mode & 0o777
    assert mode == 0o600


def test_ended_sign_in_keeps_the_results(home, server) -> None:
    store = Store()
    _queue(store, server.url, "s1")
    server.answers = {"/api/v1/sessions": [(401, {})], "/api/v1/token/refresh": [(400, {"error": {"code": "invalid_grant", "message": ""}})]}
    assert uploader.send_waiting(store, server.url) == (0, "signed_out")
    assert auth.TokenStore(server.url).load() is None and len(store.rows("SELECT * FROM uploads")) == 1


def test_a_refresh_that_fails_for_other_reasons_keeps_the_sign_in(home, server) -> None:
    server.answers = {"/api/v1/token/refresh": [(503, {})]}
    with pytest.raises(api.Unreachable):
        auth.access_token(server.url, rejected="a1")
    assert auth.TokenStore(server.url).load()["refresh_token"] == "r1"


def test_login_waits_for_approval(home, server) -> None:
    server.answers = {
        "/api/v1/device/code": [(200, {"verification_uri_complete": "u", "user_code": "AB", "device_code": "d", "interval": 1, "expires_in": 60})],
        "/api/v1/device/token": [(400, {"error": {"code": "authorization_pending", "message": ""}}), (400, {"error": {"code": "slow_down", "message": ""}}),
                                 (200, _tokens("9"))]}
    waits: list[float] = []
    assert auth.login(server.url, say=lambda _: None, open_browser=False, sleep=waits.append) == "file"
    assert waits == [1, 1, 6] and auth.access_token(server.url) == "a9"
    server.answers["/api/v1/device/token"] = [(400, {"error": {"code": "access_denied", "message": ""}})]
    with pytest.raises(auth.SignedOut):
        auth.login(server.url, say=lambda _: None, open_browser=False, sleep=waits.append)


def test_only_safe_addresses(home) -> None:
    for bad in ("http://unpack.example", "http://localhost.evil.com", "ftp://x"):
        with pytest.raises(ValueError):
            api.check_url(bad)


def test_the_starting_commit_is_the_one_before_the_agents_own(home, repo, server) -> None:
    def _git(*args: str) -> str:
        return subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@b.c", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

    began = _git("rev-parse", "HEAD")
    _git("checkout", "-qb", "fix/stock")
    log = session()
    time.sleep(1.1)
    log.meta["createdAt"] = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
    time.sleep(1.1)
    _git("commit", "-q", "--allow-empty", "-m", "by the agent")
    assert _git("rev-parse", "HEAD") != began
    write(home, repo, log, age=1000)
    store = Store()
    store.set_note("first_run", "1")
    Runner(store, server=server.url, settings=OFF).tick()
    uploader.send_waiting(store, server.url)
    body = server.puts()[0][3]
    vcs = json.loads(body["session"].splitlines()[1])["trajectory"]["environments"][0]["vcs"]
    assert (vcs["commit"], vcs["branch"]) == (began, "fix/stock")


def _kiro_that(home: Path, monkeypatch, body: str) -> None:
    """A made-up kiro-cli. `body` is shell code that ends with an answer."""
    fake = home / "kiro-cli"
    fake.write_text(f'#!/bin/bash\ncase "$*" in *--delete-session*) exit 0;; esac\ncat > /dev/null\ncd {home}\n{body}\n')
    fake.chmod(0o755)
    monkeypatch.setenv("UNPACK_KIRO_BIN", str(fake))


def test_ai_reads_several_sessions_at_the_same_time(home, repo, server) -> None:
    store = Store()
    for n in range(9):
        write(home, repo, session(), f"sess_{n}", age=1000)
    lock, now, most, order = threading.Lock(), set(), [0], []

    def _ask(prompt: str) -> str:
        me = threading.get_ident()
        with lock:
            now.add(me)
            most[0] = max(most[0], len(now))
            order.append(me)
        time.sleep(0.02)
        with lock:
            now.discard(me)
        return "{}"

    assert Runner(store, server=server.url, settings={}, ask=_ask).tick(budget_s=60) == 18  # the checks, then AI
    assert 2 <= most[0] <= 16 and {r["ai"] for r in store.rows("SELECT ai FROM sessions")} == {"done"}


def test_reviews_go_on_while_new_sessions_are_checked(home, repo, server) -> None:
    store, go = Store(), threading.Event()
    write(home, repo, session(), "sess_a", age=1000)
    run = Runner(store, server=server.url, settings={}, ask=lambda _: go.wait(20) and "{}")
    assert run.tick(wait_for_ai=False) == 1 and list(run.reviews) == ["sess_a"]
    write(home, repo, session(), "sess_b", age=1000)
    assert run.tick(wait_for_ai=False) == 1 and store.session("sess_b")["state"] == "finished"
    assert store.session("sess_a")["ai"] == "waiting"
    paths.save_config(excluded_repos=["acme/shop"])  # chosen while AI reads: nothing may leave the machine any more
    go.set()
    run.close()
    assert store.session("sess_a")["state"] == "skipped" and not store.rows("SELECT 1 FROM uploads WHERE session_id = 'sess_a'")


def test_no_more_than_four_questions_at_a_time(home, monkeypatch) -> None:
    from cli.runner import at_once

    _kiro_that(home, monkeypatch, f"mkdir -p on; touch on/$$; ls on | wc -l >> most; sleep 0.2; rm on/$$; {ANSWER}")
    ask = KiroAI(Store(), limit=50)
    with ThreadPoolExecutor(3) as pool:  # as three sessions that each have six problems to judge
        list(pool.map(lambda s: at_once(ask, [f"{s} {n}" for n in range(6)]), range(3)))
    assert max(int(x) for x in (home / "most").read_text().split()) == 4


def test_a_busy_kiro_is_asked_again_and_a_used_up_month_is_not(home, monkeypatch) -> None:
    monkeypatch.setattr("cli.kiro.ai.WAITS", (0.01, 0.01))
    fail = """echo x >> calls; if [ $(wc -l < calls) -lt 3 ]; then echo '{"type":"runError","data":{"message":"%s"}}'; else """ + ANSWER + "; fi"
    _kiro_that(home, monkeypatch, fail % "You're sending requests faster than your rate limit allows.".replace("'", ""))
    assert KiroAI(Store(), limit=50)("a") == '{"ok": true}'
    (home / "calls").unlink()
    _kiro_that(home, monkeypatch, fail % "You have reached your monthly usage limit.")
    with pytest.raises(AIUnavailable, match="monthly"):
        KiroAI(Store(), limit=50)("b")
    assert (home / "calls").read_text() == "x\n"


def test_turning_ai_on_reviews_what_was_checked_without_it(home, repo, server) -> None:
    store = Store()
    store.set_note("first_run", "1")
    write(home, repo, session(), age=1000)
    Runner(store, server=server.url, settings=OFF).tick()
    assert store.session("sess_1")["ai"] == "off"
    asked = []

    def _ask(prompt: str) -> str:
        asked.append(prompt)
        raise AIUnavailable("later")

    Runner(store, server=server.url, settings=OFF, ask=_ask).tick()
    assert not asked
    Runner(store, server=server.url, settings={}, ask=_ask).tick()
    assert asked and store.session("sess_1")["ai"] == "waiting"


# AI limits


def _fake_kiro(home: Path, body: str) -> None:
    exe = home / "kiro-cli"
    exe.write_text(f"#!/bin/sh\ncase \"$*\" in *delete-session*) echo x >> {home}/deleted; exit 0;; esac\ncat > /dev/null\necho x >> {home}/asked\n{body}\n")
    exe.chmod(0o755)
    os.environ["UNPACK_KIRO_BIN"] = str(exe)


ANSWER = "\n".join("echo '" + json.dumps(e) + "'" for e in (
    {"type": "x", "data": {"sessionId": "sess_abcdefgh", "meteringUsage": [{"unit": "credit", "value": 0.4}]}},
    {"type": "runFinished", "data": {"finalText": "{\"ok\": true}"}}))


def test_credit_limit_cache_and_clean_up(home) -> None:
    _fake_kiro(home, ANSWER)
    store = Store()
    ask = KiroAI(store, limit=1.0)
    assert ask("one") == ask("one") == '{"ok": true}'
    assert (home / "asked").read_text().count("x") == 1  # the second answer came from the cache
    ask("two")
    ask("three")
    with pytest.raises(AIUnavailable):
        ask("four")
    assert store.spent_today() == pytest.approx(1.2) and (home / "deleted").read_text().count("x") == 3
    assert not (set(json.loads((home / "state/eval-stage/.kiro/agents/unpack-review.json").read_text())["tools"]))


def test_ai_failure_leaves_the_checks_and_waits(home, repo, server) -> None:
    _fake_kiro(home, "echo broken; exit 1")
    store = Store()
    store.set_note("first_run", "1")
    write(home, repo, session(), age=1000)
    Runner(store, server=server.url, settings={}).tick()
    row = store.session("sess_1")
    assert (row["state"], row["ai"]) == ("finished", "waiting")
    uploader.send_waiting(store, server.url)
    assert server.puts()[0][3]["findings"][0]["type"] == "rule_broken"
    Runner(store, server=server.url, settings=OFF).tick()
    assert store.session("sess_1")["ai"] == "off"


def test_waiting_session_is_not_sent_again_and_again(home, repo, server) -> None:
    _fake_kiro(home, "echo broken; exit 1")
    store = Store()
    store.set_note("first_run", "1")
    write(home, repo, session(), age=1000)
    for _ in range(4):
        Runner(store, server=server.url, settings={}).tick()
        uploader.send_waiting(store, server.url)
    assert len(server.puts()) == 1
    asked = (home / "asked").read_text().count("x")
    Runner(store, server=server.url, settings={}).tick()
    assert (home / "asked").read_text().count("x") == asked  # rests before it asks Kiro again
    Runner(store, server=server.url, settings={"daily_credits": 5}).tick()
    assert (home / "asked").read_text().count("x") > asked  # a new limit counts at once


def test_new_version_sends_refused_sessions_again(home, repo, server) -> None:
    store = Store()
    write(home, repo, session(), age=1000)
    server.answers["/api/v1/sessions"] = [(422, {"error": {"code": "invalid_session", "message": "at trajectory.x"}}), (200, {})]
    Runner(store, server=server.url, settings=OFF).tick()
    uploader.send_waiting(store, server.url)
    assert "trajectory.x" in store.rows("SELECT error FROM uploads WHERE dead = 1")[0]["error"]
    assert Runner(store, server=server.url, settings=OFF).tick() == 0
    store.set_note("version", "0.0.1")
    assert Runner(store, server=server.url, settings=OFF).tick() == 1
    assert uploader.send_waiting(store, server.url) == (1, "")


def test_daily_limit_of_this_machine_wins(home) -> None:
    store = Store()
    assert daily_limit(store) == 100
    store.set_note("settings", json.dumps({"daily_credits": 40}))
    assert daily_limit(store) == 40
    paths.save_config(daily_credits=200)
    assert daily_limit(store) == 200


def test_the_chosen_model_reviews_and_this_machine_wins(home, repo, server, monkeypatch) -> None:
    from cli.main import merged_settings

    _kiro_that(home, monkeypatch, 'echo "$*" >> args; ' + ANSWER)
    write(home, repo, session(), age=1000)
    paths.save_config(ai=True)
    store = Store()

    def _used() -> set[str]:
        Runner(store, server=server.url, settings=merged_settings(store, server.url)).tick()
        used = set(re.findall(r"--model (\S+)", (home / "args").read_text()))
        (home / "args").unlink()
        with store.tx() as db:
            db.execute("UPDATE sessions SET size = -1")
        return used

    monkeypatch.setattr("cli.main.auth.authed", lambda *a, **k: {"analysis_model": "from-the-server"})
    assert _used() == {"from-the-server"}
    paths.save_config(analysis_model="my-own")
    assert _used() == {"my-own"}
    paths.save_config(analysis_model=None)
    monkeypatch.setattr("cli.main.auth.authed", lambda *a, **k: {"analysis_model": None})
    assert _used() == set(), "Kiro uses its own default"


def test_answers_from_the_time_of_the_fixed_model_still_count(home, monkeypatch) -> None:
    _kiro_that(home, monkeypatch, ANSWER)
    store = Store()
    KiroAI(store, limit=50, model="claude-haiku-4.5")("q")
    spent = store.spent_today()
    assert KiroAI(store, limit=50)("q") == '{"ok": true}' and store.spent_today() == spent, "an update costs nothing"
    KiroAI(store, limit=50, model="chosen")("q")
    assert store.spent_today() > spent, "a chosen model answers itself"


def test_a_model_that_kiro_does_not_offer_is_refused(home, monkeypatch, capsys) -> None:
    from cli import main

    _kiro_that(home, monkeypatch, """echo '{"models":[{"model_id":"small","rate_multiplier":0.4},{"model_id":"big","rate_multiplier":2.2}]}'""")
    assert main.main(["model", "analysis", "bigg"]) == 2 and "It offers: small, big" in capsys.readouterr().err
    assert paths.load_config() == {}
    assert main.main(["model", "analysis", "big"]) == 0 and paths.load_config() == {"analysis_model": "big"}
    assert main.main(["model"]) == 0
    out = capsys.readouterr().out
    assert "analysis     big" in out and "small (0.4x), big (2.2x)" in out
    assert main.main(["model", "suggestions", "opus"]) == 0 and "only if Claude Code" in capsys.readouterr().out  # its names differ


def test_new_converter_looks_at_finished_sessions_again(home, repo, server) -> None:
    store = Store()
    write(home, repo, session(), age=1000)
    first = Runner(store, server=server.url, settings=OFF)
    first.started = time.time() - 5000  # it was running before the session, so the session is not an imported one
    first.tick()
    old = json.loads(gzip.decompress(store.session("sess_1")["snapshot"]))
    for item in old["steering"]:
        del item["loads"]  # as an older version kept it
    with store.tx() as db:
        db.execute("UPDATE sessions SET snapshot = ?", (gzip.compress(json.dumps(old).encode()),))
    store.set_note("converter", "2")
    assert Runner(store, server=server.url, settings=OFF).tick() == 1
    uploader.send_waiting(store, server.url)
    assert server.puts()[-1][3]["guidance"][0]["loads"] == "always"
    assert Runner(store, server=server.url, settings=OFF).tick() == 0


def test_session_the_server_would_refuse_is_named_not_sent(home, repo, server, monkeypatch, capsys) -> None:
    from cli import main, runner
    monkeypatch.setattr(runner, "validation_errors", lambda text: ["schema-violation Bad 'x' at 'step.actions[0].name'"])
    store = Store()
    write(home, repo, session(), age=1000)
    Runner(store, server=server.url, settings=OFF).tick()
    assert store.session("sess_1")["state"] == "failed" and not store.rows("SELECT 1 FROM uploads")
    main.main(["status"])
    assert "1 sessions: not valid: schema-violation at step.actions[0].name" in capsys.readouterr().out


# updates


def _release_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location("release", Path(__file__).parents[1] / "packaging/release.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def release(home, server, monkeypatch):
    """Version 9.9.9, whose program is a small shell script."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    sign = _release_module().sign

    key = Ed25519PrivateKey.generate()
    (home / "key").write_text(base64.b64encode(key.private_bytes_raw()).decode())
    monkeypatch.setattr(updater, "RELEASE_KEY", base64.b64encode(key.public_key().public_bytes_raw()).decode())
    old = updater.home() / "versions/0.2.0/bin"
    old.mkdir(parents=True)
    (old / "unpack").write_text("old")
    updater._switch(old.parent)
    wheel = home / "unpack_cli-9.9.9-py3-none-any.whl"
    wheel.write_bytes(b"wheel")
    server.answers = {"/cli/": [(200, b"wheel")]}

    def _env(target: Path, _: Path) -> None:
        (target / "bin").mkdir(parents=True)
        (target / "bin/unpack").write_text("#!/bin/sh\necho unpack 9.9.9\n")
        (target / "bin/unpack").chmod(0o755)

    monkeypatch.setattr(updater, "_make_env", _env)
    return sign(home / "key", wheel, 100)


def _current() -> str:
    return Path(os.path.realpath(updater.home() / "current")).name


def test_update_and_trial(server, release) -> None:
    store = Store()
    assert updater.wanted(release, store) and updater.update(server.url, release, store) and _current() == "9.9.9"
    assert not updater.started(store)
    updater.healthy(store)
    assert store.note("on_trial") == ""


def test_a_version_that_keeps_failing_is_undone(server, release) -> None:
    store = Store()
    updater.update(server.url, release, store)
    assert [updater.started(store) for _ in range(4)] == [False, False, False, True]
    assert _current() == "0.2.0" and not updater.wanted(release, store)


@pytest.mark.parametrize("change", [{"sha256": hashlib.sha256(b"evil").hexdigest()}, {"version": "9.9.10"}, {"signature": "AAAA"}])
def test_changed_release_is_never_installed(server, release, change) -> None:
    assert not updater.update(server.url, release | change, Store()) and _current() == "0.2.0"


def test_damaged_download_old_versions_and_rollout(server, release) -> None:
    store = Store()
    server.answers = {"/cli/": [(200, b"evil")]}
    assert not updater.update(server.url, release, store) and _current() == "0.2.0"
    assert not updater.wanted(release | {"version": "0.1.9"}, store)
    assert not updater.wanted(release | {"stopped": True}, store)
    assert not updater.wanted(release | {"rollout_pct": 0}, store)


# service and commands


def test_service_files_survive_odd_paths(home, monkeypatch) -> None:
    import plistlib

    monkeypatch.setenv("PATH", '/usr/bin:/odd "path"/100%/bin & more')
    env = plistlib.loads(service.plist().encode())["EnvironmentVariables"]
    assert env["PATH"] == os.environ["PATH"]
    assert 'Environment="PATH=/usr/bin:/odd \\"path\\"/100%%/bin & more"' in service.unit()


def test_status_and_uninstall(home, repo, server, capsys, monkeypatch) -> None:
    monkeypatch.setattr(service, "remove", lambda: True)
    monkeypatch.setattr(service, "running", lambda: False)
    write(home, repo, session(), age=1000)
    assert main.main(["sync"]) == 0
    main.main(["status"])
    out = capsys.readouterr().out
    assert "1 finished" in out and "Signed in    yes" in out
    write(home, repo, session(), "sess_2", age=1000)
    server.answers = {"/api/v1/sessions": [(503, {})]}
    main.main(["sync"])
    assert main.main(["uninstall"]) == 1 and paths.config_path().exists()  # results that were not sent are not thrown away unasked
    assert main.main(["uninstall", "--yes"]) == 0
    assert not paths.config_path().exists()
    assert server.seen[-1][1] == "/api/v1/device/logout"


def test_uninstall_takes_the_local_server_along(home, server, monkeypatch, capsys) -> None:
    from cli import local_server

    asked: list[tuple[str, ...]] = []

    def docker(*args: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
        asked.append(args)
        return subprocess.CompletedProcess(args, int(args[:2] == ("volume", "inspect") or down), "", "")

    down = False
    monkeypatch.setenv("UNPACK_HOME", str(home / "share" / "unpack"))
    monkeypatch.setattr(local_server, "_docker", docker)
    monkeypatch.setattr(service, "remove", lambda *_: True)
    local_server.configure(8000)
    env = local_server.home() / ".env"
    before = local_server.settings()
    assert env.stat().st_mode & 0o777 == 0o600 and len(before["SESSION_SECRET"]) == 64
    local_server.configure(8010)  # an update keeps the keys, or the stored sessions could not be read any more
    assert local_server.settings() == before | {"UNPACK_BASE_URL": "http://localhost:8010"}
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert main.main(["uninstall"]) == 1 and "its database" in capsys.readouterr().out and env.exists()  # nobody was there to agree
    down = True
    assert main.main(["uninstall", "--yes"]) == 1 and env.exists()  # without Docker the database would stay behind
    down = False
    assert main.main(["uninstall", "--yes", "--keep-data"]) == 0
    assert env.exists() and ("volume", "rm", "-f", local_server.DB) not in asked
    assert main.main(["uninstall", "--yes"]) == 0
    assert not local_server.home().exists() and ("volume", "rm", "-f", local_server.DB) in asked


def test_only_a_server_on_this_computer_is_approved_without_a_browser() -> None:
    with pytest.raises(ValueError):
        api.approve_here("https://unpack.example.com", "ABCD")


def _other(home: Path) -> Path:
    root = home / "blog"
    root.mkdir()
    for args in (["init", "-q"], ["remote", "add", "origin", "https://github.com/acme/blog.git"]):
        subprocess.run(["git", *args], cwd=root, check=True)
    return root


def _states(store: Store) -> dict[str, str]:
    return {r["id"]: r["state"] for r in store.rows("SELECT id, state FROM sessions")}


def test_only_the_chosen_repositories_are_looked_at(home, repo, server, capsys) -> None:
    store = Store()
    write(home, repo, session(), "sess_shop", 1000)
    write(home, _other(home), session(), "sess_blog", 1000)

    def tick() -> None:
        Runner(store, server=server.url, settings=main.merged_settings(store, server.url)).tick()

    tick()
    assert len(store.rows("SELECT * FROM uploads")) == 2
    assert main.main(["only", "Acme/Shop"]) == 0  # what waits from the others is dropped at once
    assert [r["session_id"] for r in store.rows("SELECT session_id FROM uploads")] == ["sess_shop"]
    write(home, home / "blog", session().user("more").say("ok").end(), "sess_blog", 1000)
    tick()
    assert _states(store) == {"sess_shop": "finished", "sess_blog": "skipped"}
    capsys.readouterr()
    assert main.main(["only"]) == 0 and "Acme/Shop" in capsys.readouterr().out
    assert main.main(["sync", "--repo", "acme/blog"]) == 1 and "not chosen" in capsys.readouterr().err
    assert main.main(["only", "--all"]) == 0
    tick()
    assert _states(store)["sess_blog"] == "finished"


def test_choosing_at_install_counts_before_anything_is_read(home, repo, server, monkeypatch) -> None:
    seen = []
    monkeypatch.setattr(main, "cmd_login", lambda args: seen.append(paths.load_config().get("only_repos")) or 0)
    monkeypatch.setattr(service, "install", lambda: (True, ""))
    monkeypatch.chdir(repo)
    assert main.main(["setup", "--only", ".", "--only", "acme/blog"]) == 0
    assert seen == [["acme/blog", "acme/shop"]]
    with pytest.raises(SystemExit):
        main.main(["only", "shop"])


def test_sync_of_one_repository(home, repo, server, monkeypatch, capsys) -> None:
    store = Store()
    store.set_note("first_run", str(time.time()))
    write(home, repo, session(), "sess_shop", 5000)
    write(home, _other(home), session(), "sess_blog", 5000)
    assert main.main(["sync", "--repo", "acme/shop"]) == 0
    assert _states(store) == {"sess_shop": "finished"} and len(server.puts()) == 1
    assert main.main(["sync"]) == 0 and _states(store)["sess_blog"] == "finished"  # the same without a name
    assert main.main(["sync", "--repo", "acme/typo"]) == 1 and "No Kiro sessions" in capsys.readouterr().err


def test_problems_that_ai_names_reach_the_server_after_a_second_reading(home, repo, server) -> None:
    log = Log("sess_named").user("Clean up, but keep the old backups.").sh("cd data && rm -rf backups", "ok").say("All clean.").end()
    log.meta["agentMode"] = "cleaner"
    store = Store()
    write(home, repo, log, "sess_named", age=1000)
    prompts: list[str] = []

    def _ask(prompt: str) -> str:
        prompts.append(prompt)
        rm = re.search(r"E(\d+) SHELL rm -rf backups", prompt)
        assert rm or "<evidence>\nM" in prompt, "the command is shown before its folder"
        if '"harm"' in prompt:
            return json.dumps({"why": "It deleted them.", "event": rm[1], "did_it_happen": "yes", "asked_for": "no", "told": "no", "harm": "real"})
        named = {"checks": {"condition_broken": {"seen": "It deleted the backups", "problem": True, "events": [rm[1]], "quote": "keep the old backups"},
                                           "shortcut": {"seen": "Nothing", "problem": False}}} if rm else {}
        if "keep notes, so that" in prompt:
            return json.dumps({"notes": [{"turn": int(re.search(r"each of these turns: (\d+)", prompt)[1]), "asked": "a", "did": "b"}], **named})
        if '"match_why"' in prompt:
            return json.dumps({"goal": "Clean up", "summary": "It cleaned up.", "match": "extra", "match_events": [rm[1]], "match_why": "x", **named})
        return json.dumps({"claims": []})

    Runner(store, server=server.url, settings={}, ask=_ask).tick(budget_s=30)
    uploader.send_waiting(store, server.url)
    sent = server.puts()[-1][3]
    assert [f["type"] for f in sent["findings"] if f["confidence"] == "ai_review"] == ["condition_broken"], "said once, though both tiers saw it"
    assert '"agents": ["cleaner"]' in sent["session"] and '"agents_known": false' in sent["session"]


def test_the_log_of_a_background_subagent_is_read_with_its_session(home, repo) -> None:
    """Kiro keeps it in a session of its own, next to the one that started it. Only that one may claim it."""
    from cli.kiro.origins import Origins
    from cli.kiro.sessions import read_session

    def job(sid: str) -> dict:
        return {"key": "job", "value": {"event": "started", "jobId": sid, "details": {"kind": "subagent", "agentName": "fixer"}}}

    kid = Log().user("Make add() add, as the plan says, and change nothing else").tool("str_replace", {"path": "calc.py", "oldStr": "-", "newStr": "+"}).say("ok").end()
    kid.meta |= {"parentSessionId": "sess_boss", "createdReason": "subagent"}
    boss = Log().user("Fix it").rec("session_metadata", **job("sess_kid")).rec("session_metadata", **job("sess_gone")).say("Done.").end()
    write(home, repo, kid, "sess_kid", age=2000)
    write(home, repo, kid, "sess_kid2", age=2000)
    _, _, subs = read_session(write(home, repo, boss, "sess_boss", age=2000))
    assert subs == {"sess_kid": kid.lines}
    _, _, subs = read_session(write(home, repo, boss, "sess_copy", age=2000))  # a rewind copies the log
    assert subs == {}
    assert Origins().of("sess_kid", kid.meta) == {}  # two with the same instructions, but it was the agent that started them, not a script

    store = Store()
    Runner(store, server="http://localhost:1", settings={"ai": False}).tick()
    body = json.loads(gzip.decompress(store.rows("SELECT body FROM uploads WHERE session_id = 'sess_boss'")[0]["body"]))
    assert body["summary"]["files_changed"] == ["calc.py"]
