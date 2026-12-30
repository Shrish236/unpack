"""Running the server: health, the website, install files, settings, the job queue, the worker and talking to GitHub."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from sqlalchemy import select, text

from server.app import main
from server.app.config import Settings, require_valid_settings, settings
from server.app.db import session_scope
from server.app.github.service import GitHubError, GitHubService, RateLimited
from server.app.jobs import handlers, queue, worker
from server.app.models import Job


async def _jobs() -> list[tuple]:
    async with session_scope() as db:
        return [tuple(r) for r in (await db.execute(select(Job.type, Job.status, Job.attempts, Job.last_error).order_by(Job.id))).all()]


async def _sql(sql: str) -> None:
    async with session_scope() as db:
        await db.execute(text(sql))


# pages and files


async def test_ready_only_with_a_database_and_a_living_worker(anon, monkeypatch) -> None:
    assert (await anon.get("/healthz")).json() == {"ok": True}
    await _sql("CREATE TABLE IF NOT EXISTS worker_heartbeat (worker_id text primary key, beat_at timestamptz)")
    await _sql("DELETE FROM worker_heartbeat")
    res = await anon.get("/readyz")
    assert res.status_code == 503 and res.json() == {"postgres": "ok", "worker_heartbeat_age_s": None, "worker": "failing"}
    stop = asyncio.Event()
    beat = asyncio.create_task(worker.heartbeat(stop))
    for _ in range(100):
        await asyncio.sleep(0.05)
        if (await anon.get("/readyz")).status_code == 200:
            break
    stop.set()
    await beat
    assert (await anon.get("/readyz")).json()["worker"] == "ok"
    await _sql("UPDATE worker_heartbeat SET beat_at = now() - interval '2 minutes'")
    assert (await anon.get("/readyz")).status_code == 503

    def _gone():
        raise OSError("no database")
    monkeypatch.setattr(main, "session_scope", _gone)
    res = await anon.get("/readyz")
    assert res.status_code == 503 and res.json() == {"postgres": "failing", "worker": "failing"}


async def test_every_page_is_the_website_and_wrong_addresses_are_not(anon, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(main, "DIST_DIR", tmp_path)
    assert "Build web/dist" in (await anon.get("/")).json()["message"]
    (tmp_path / "index.html").write_text("<p>the website</p>")
    (tmp_path / "theme.js").write_text("dark()")
    (tmp_path / "secret.txt").write_text("no")
    for path in ("/", "/sessions/abc", "/secret.txt", "/repos/1?x=2"):
        res = await anon.get(path)
        assert res.text == "<p>the website</p>" and res.headers["cache-control"] == "no-cache", path
    assert (await anon.get("/theme.js")).text == "dark()"
    for path in ("/api/nothing", "/auth/nothing", "/assets/none.js", "/cli/../.env"):
        assert (await anon.get(path)).status_code == 404 or path.endswith(".env"), path
    head = (await anon.get("/", headers={"x-request-id": "r1"})).headers
    assert head["x-request-id"] == "r1" and "frame-ancestors 'none'" in head["content-security-policy"] and head["x-content-type-options"] == "nosniff"
    assert (await anon.get("/api/me")).headers["cache-control"] == "no-store"


async def test_wrong_input_names_the_field_and_never_its_value(ana) -> None:
    res = await ana.web.patch("/api/me/settings", json={"daily_credits": "geheim"})
    assert res.status_code == 400 and res.json()["error"]["code"] == "invalid_payload"
    assert "daily_credits" in res.text and "geheim" not in res.text


async def test_install_script_and_the_newest_package(anon, tmp_path, monkeypatch) -> None:
    import hashlib

    monkeypatch.setattr(settings, "CLI_DIR", str(tmp_path))
    res = await anon.get("/install.sh")
    assert res.status_code == 503 and "exit 1" in res.text
    for v in ("0.9.0", "0.10.0"):
        (tmp_path / f"unpack_cli-{v}-py3-none-any.whl").write_bytes(v.encode())
    script = (await anon.get("/install.sh")).text
    assert "0.10.0" in script and hashlib.sha256(b"0.10.0").hexdigest() in script and "https://unpack.test" in script
    assert not any(mark in script for mark in ("@SERVER@", "@VERSION@", "@SHA256@"))
    assert (await anon.get("/cli/unpack_cli-0.10.0-py3-none-any.whl")).content == b"0.10.0"
    (tmp_path / "other.txt").write_text("x")
    for name in ("other.txt", "unpack_cli-9.9.9-py3-none-any.whl", "..%2Fother.txt"):
        assert (await anon.get(f"/cli/{name}")).status_code == 404


async def test_the_program_is_told_about_a_release(ana, tmp_path, monkeypatch) -> None:
    laptop, file = await ana.laptop(), tmp_path / "release.json"
    monkeypatch.setattr(settings, "CLI_RELEASE_FILE", str(file))

    async def _told():
        return (await laptop.get("/api/v1/cli/config")).json()["release"]
    assert await _told() is None
    file.write_text('{"version": "1.0.0"}')
    assert await _told() is None
    whole = {"version": "1.0.0", "url": "u", "sha256": "h", "signature": "s"}
    file.write_text(json.dumps(whole | {"rollout_pct": 10, "note": "internal"}))
    assert await _told() == whole | {"rollout_pct": 10, "stopped": False}
    laptop.headers["User-Agent"] = "unpack-cli/0.0.1"
    res = await laptop.put("/api/v1/sessions/sess_x", json={})
    assert res.status_code == 426 and "update needed" in res.text


# settings


GOOD = {"UNPACK_BASE_URL": "https://u.test", "DATABASE_URL": "postgresql://x", "SESSION_SECRET": "s" * 32, "TOKEN_ENCRYPTION_KEY": "Yx4bq7Pn1hjVQ1xq0mD3xV0aXlYl7vHk1m3Pz0cQe6U=",
        "LLM_API_KEY": "", "DEV_VIEWER_LOGIN": "", "SETUP_CODE": "c" * 20, "GITHUB_APP_ID": "", "GITHUB_CLIENT_ID": "", "GITHUB_CLIENT_SECRET": "", "GITHUB_WEBHOOK_SECRET": ""}


@pytest.mark.parametrize(("change", "says"), [
    ({}, None), ({"UNPACK_BASE_URL": "http://localhost:8000", "SETUP_CODE": "", "DEV_VIEWER_LOGIN": "me"}, None), ({"SETUP_CODE": "", "GITHUB_CLIENT_ID": "a", "GITHUB_CLIENT_SECRET": "b"}, None),
    ({"UNPACK_BASE_URL": ""}, "UNPACK_BASE_URL is not set"), ({"DATABASE_URL": ""}, "DATABASE_URL"), ({"SESSION_SECRET": ""}, "SESSION_SECRET is not set"), ({"SESSION_SECRET": "short"}, "32 characters"),
    ({"UNPACK_BASE_URL": "http://u.test"}, "https://"), ({"UNPACK_BASE_URL": "http://localhost.evil.test"}, "https://"), ({"DEV_VIEWER_LOGIN": "me"}, "signs everyone in"), ({"SETUP_CODE": ""}, "sign-in needs"),
    ({"SETUP_CODE": "short"}, "20 characters"), ({"GITHUB_APP_ID": "1"}, "GITHUB_WEBHOOK_SECRET"), ({"TOKEN_ENCRYPTION_KEY": ""}, "is not set"), ({"TOKEN_ENCRYPTION_KEY": "abc"}, "not a valid"),
])
def test_unsafe_settings_stop_the_start(change, says, monkeypatch) -> None:
    s = Settings(**(GOOD | change))
    problems = s.required_problems()
    assert problems == [] if says is None else any(says in p for p in problems), problems
    if says:
        monkeypatch.setattr("server.app.config.settings", s)
        with pytest.raises(SystemExit, match="refuses to start"):
            require_valid_settings()


# jobs


async def _run_slot(until) -> None:
    stop = asyncio.Event()
    slot = asyncio.create_task(worker.job_slot(stop))
    try:
        for _ in range(100):
            await asyncio.sleep(0.05)
            if await until():
                return
        raise AssertionError(f"still waiting: {await _jobs()}")
    finally:
        stop.set()
        await slot


async def test_waiting_jobs_with_one_key_are_one_job(db_ready) -> None:
    assert await queue.enqueue_standalone("a", {}, dedupe_key="k") and await queue.enqueue_standalone("a", {}, dedupe_key="k") is None
    job = await queue.claim()
    assert job and job["attempts"] == 1 and await queue.claim() is None
    assert await queue.enqueue_standalone("a", {}, dedupe_key="k"), "work that arrives while it runs gets its own job"


async def test_two_workers_never_take_the_same_job(db_ready) -> None:
    for i in range(6):
        await queue.enqueue_standalone("a", {"i": i})
    got = await asyncio.gather(*(queue.claim() for _ in range(8)))
    assert sorted(j["payload"]["i"] for j in got if j) == list(range(6))


async def test_a_failing_job_is_tried_again_then_given_up_without_private_text(db_ready, monkeypatch) -> None:
    ran = []

    async def _dispatch(kind, payload):
        ran.append(kind)
        if kind == "bad":
            raise ValueError("the text of a session")
    monkeypatch.setattr(worker, "dispatch", _dispatch)
    monkeypatch.setattr(queue, "retry_later", lambda i, n, e, delay_seconds=None, real=queue.retry_later: real(i, n, e, delay_seconds=0))
    await queue.enqueue_standalone("bad", {}, max_attempts=3)
    await queue.enqueue_standalone("good", {})

    async def _over():
        return {j[1] for j in await _jobs()} == {"failed", "done"}
    await _run_slot(_over)
    assert await _jobs() == [("bad", "failed", 3, "ValueError"), ("good", "done", 1, None)] and ran.count("bad") == 3


async def test_a_rate_limit_decides_when_to_try_again(db_ready, monkeypatch) -> None:
    async def _dispatch(kind, payload):
        raise RateLimited(500)
    monkeypatch.setattr(worker, "dispatch", _dispatch)
    await queue.enqueue_standalone("a", {})

    async def _waits():
        return (await _jobs())[0][3] == "RateLimited"
    await _run_slot(_waits)
    async with session_scope() as db:
        wait = (await db.execute(text("SELECT extract(epoch FROM run_after - now()) FROM jobs"))).scalar_one()
    assert 400 < wait <= 500


async def test_jobs_of_a_dead_worker_come_back_and_old_ones_go(db_ready) -> None:
    await queue.enqueue_standalone("a", {}, max_attempts=2)
    for left in ("queued", "failed"):
        await queue.claim()
        assert await queue.reset_stuck(600) == 0
        await _sql("UPDATE jobs SET locked_at = now() - interval '1 hour'")
        assert await queue.reset_stuck(600) == 1 and (await _jobs())[0][1] == left
    await queue.drop_old()
    assert len(await _jobs()) == 1
    await _sql("UPDATE jobs SET created_at = now() - interval '8 days'")
    await queue.enqueue_standalone("waits", {})
    await _sql("UPDATE jobs SET created_at = now() - interval '8 days'")
    await queue.drop_old()
    assert [j[0] for j in await _jobs()] == ["waits"]


async def test_every_kind_of_job_that_is_queued_can_run(db_ready) -> None:
    import re
    from pathlib import Path

    code = "\n".join(p.read_text() for p in Path(main.__file__).parent.rglob("*.py"))
    queued = set(re.findall(r'enqueue(?:_standalone)?\((?:db, |session, )?"(\w+)"', code))
    known = set(re.findall(r'"(\w+)": \w+_job', Path(handlers.__file__).read_text()))
    assert queued and queued <= known
    with pytest.raises(ValueError, match="unknown job type"):
        await handlers.dispatch("nonsense", {})


async def test_the_hourly_work_is_queued_once(db_ready, monkeypatch) -> None:
    stop = asyncio.Event()

    async def _once(stop, seconds):
        stop.set()
    monkeypatch.setattr(worker, "_sleep", _once)
    for loop in (worker.daily_loop, worker.pulls_loop, worker.recovery_loop, worker.daily_loop):
        stop.clear()
        await loop(stop)
    assert [j[0] for j in await _jobs()] == ["retention", "follow_pulls"]


# GitHub


def _github(*answers: httpx.Response) -> tuple[GitHubService, list[httpx.Request]]:
    left, seen = list(answers), []

    def _handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return left.pop(0)
    return GitHubService("https://api.gh.test", transport=httpx.MockTransport(_handle)), seen


async def test_github_errors_and_limits(monkeypatch) -> None:
    async def _now(_):
        return None
    monkeypatch.setattr("server.app.github.service.asyncio.sleep", _now)
    gh, seen = _github(httpx.Response(502), httpx.Response(503), httpx.Response(200, json={"a": 1}))
    assert (await gh.request_json("GET", "/x", token="t"))[0] == {"a": 1} and len(seen) == 3 and seen[0].headers["authorization"] == "Bearer t"
    gh, seen = _github(*[httpx.Response(500, text="oops")] * 4)
    with pytest.raises(GitHubError) as e:
        await gh.request_json("GET", "/x")
    assert (e.value.status, e.value.body, len(seen)) == (500, "oops", 3)
    gh, _ = _github(httpx.Response(429, headers={"retry-after": "7"}), httpx.Response(403, headers={"x-ratelimit-remaining": "0"}), httpx.Response(403, json={"message": "no"}))
    for wait in (7, 60):
        with pytest.raises(RateLimited) as limited:
            await gh.request_json("GET", "/x")
        assert limited.value.retry_after == wait
    with pytest.raises(GitHubError) as e:
        await gh.request_json("GET", "/x")
    assert e.value.body == {"message": "no"} and not isinstance(e.value, RateLimited)
    gh, _ = _github(httpx.Response(404, json={}), httpx.Response(204))
    assert (await gh.request_json("GET", "/x", allow=(404,)))[1].status_code == 404 and (await gh.request_json("DELETE", "/x"))[0] is None
    with pytest.raises(GitHubError, match="not configured"):
        gh.app_jwt()
    await gh.aclose()


# a change and its answer


async def test_a_change_is_stored_before_the_answer_is_sent(ana) -> None:
    """Whoever is told that something was saved, and looks again at once, must find it."""
    stored: list[int] = []

    async def _watched(scope, receive, send) -> None:
        async def _send(message) -> None:
            if message["type"] == "http.response.start":
                async with session_scope() as db:
                    stored.append((await db.execute(text("SELECT count(*) FROM teams WHERE name = 'Shop'"))).scalar_one())
            await send(message)

        await main.app(scope, receive, _send)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_watched), base_url="https://unpack.test", headers={"X-Unpack": "1"},
                                 cookies=ana.web.cookies) as web:
        res = await web.post("/api/teams", json={"name": "Shop"})
    assert res.is_success and stored == [1]
