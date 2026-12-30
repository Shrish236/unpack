"""Fixes written by the agent on this computer, with made-up agents."""

from __future__ import annotations

import json

import pytest

from server.app.analysis import llm, local_ai
from server.app.config import settings

KIRO = "\n".join("echo '" + json.dumps(e) + "'" for e in (
    {"type": "x", "data": {"sessionId": "sess_abcdefgh", "meteringUsage": [{"value": 0.4}]}}, {"type": "runFinished", "data": {"finalText": "from kiro"}}))
CLAUDE = "echo '" + json.dumps({"result": "from claude", "total_cost_usd": 0.4, "is_error": False}) + "'"


@pytest.fixture
def agent(tmp_path, monkeypatch):
    monkeypatch.setenv("UNPACK_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setattr(settings, "UNPACK_BASE_URL", "http://localhost:8000")

    def _make(name: str, body: str) -> None:
        exe = tmp_path / name
        exe.write_text(f"#!/bin/sh\ncat > {tmp_path}/{name}.in\necho \"$*\" >> {tmp_path}/{name}.args\npwd > {tmp_path}/{name}.cwd\n{body}\n")
        exe.chmod(0o755)
        monkeypatch.setenv({"kiro-cli": "UNPACK_KIRO_BIN", "claude": "UNPACK_CLAUDE_BIN"}[name], str(exe))
    return _make


async def test_no_key_is_needed_and_the_session_is_alone(agent, tmp_path) -> None:
    assert llm.who() is None
    with pytest.raises(llm.NoAI, match="neither"):
        await llm.ask(1, "q")
    agent("claude", CLAUDE)
    assert llm.who() == "Claude Code on this computer" and await llm.ask(1, "a question") == "from claude"
    assert (tmp_path / "claude.in").read_text() == "a question"
    args = (tmp_path / "claude.args").read_text()
    assert "--no-session-persistence" in args and "--strict-mcp-config" in args and "--tools  --" in args
    assert (tmp_path / "claude.cwd").read_text().strip().startswith(str(tmp_path / "state"))  # the CLI skips this folder
    agent("kiro-cli", KIRO)
    assert llm.who() == "Kiro on this computer" and await llm.ask(1, "q") == "from kiro"
    assert "--delete-session sess_abcdefgh" in (tmp_path / "kiro-cli.args").read_text()


async def test_the_next_agent_helps_out_and_each_has_a_limit(agent, monkeypatch) -> None:
    agent("kiro-cli", "echo not signed in >&2; exit 1")
    agent("claude", CLAUDE)
    monkeypatch.setattr(settings, "LOCAL_AI_DAILY_USD", 1.0)
    assert [await llm.ask(1, "q") for _ in range(3)] == ["from claude"] * 3
    with pytest.raises(llm.NoAI, match="limit"):
        await llm.ask(1, "q")


async def test_kiro_credits_have_one_limit_for_reviews_and_fixes(agent) -> None:
    from cli import paths
    from cli.store import Store

    agent("kiro-cli", KIRO)
    paths.save_config(daily_credits=1)
    store = Store()
    store.settle(store.reserve(1, 0.03), 0.5)  # spent on reviews
    assert await llm.ask(1, "q") == "from kiro" and store.spent_today() == pytest.approx(0.9)
    store.settle(store.reserve(1, 0.03), 0.08)
    with pytest.raises(llm.NoAI, match="limit"):
        await llm.ask(1, "q")


async def test_only_on_localhost_and_only_if_wanted(agent, monkeypatch) -> None:
    agent("kiro-cli", KIRO)
    agent("claude", CLAUDE)
    monkeypatch.setattr(settings, "LOCAL_AI", "claude")
    assert [n for n, _ in local_ai.agents()] == ["claude"]
    monkeypatch.setattr(settings, "LOCAL_AI", "off")
    assert llm.who() is None
    monkeypatch.setattr(settings, "LOCAL_AI", "auto")
    monkeypatch.setattr(settings, "UNPACK_BASE_URL", "https://unpack.example")
    assert local_ai.agents() == []


async def test_the_harness_that_a_person_uses_comes_first(agent) -> None:
    from cli import paths

    agent("kiro-cli", KIRO)
    agent("claude", CLAUDE)
    assert [n for n, _ in local_ai.agents()] == ["kiro", "claude"]
    paths.save_config(harnesses=["claude-code"])
    assert [n for n, _ in local_ai.agents()] == ["claude", "kiro"]
    paths.save_config(harnesses=["kiro", "claude-code"])
    assert [n for n, _ in local_ai.agents()] == ["kiro", "claude"]


async def test_what_went_wrong_is_named_for_each_agent(agent) -> None:
    agent("kiro-cli", "echo not signed in >&2; exit 1")
    agent("claude", "echo '{\"result\": \"\"}'")
    text, why = local_ai.ask("q")
    assert text == "" and "not signed in" in why and "empty answer" in why


async def test_the_chosen_model_writes_and_this_machine_wins(agent, tmp_path, monkeypatch) -> None:
    from cli import paths

    def _used(name: str) -> str:
        return (tmp_path / f"{name}.args").read_text().split("--model ")[-1].split()[0]
    agent("kiro-cli", KIRO)
    await llm.ask(1, "q")
    assert "--model" not in (tmp_path / "kiro-cli.args").read_text()  # its own default
    monkeypatch.setattr(settings, "SUGGESTION_MODEL", "from-the-server")
    await llm.ask(1, "q")
    assert _used("kiro-cli") == "from-the-server"
    paths.save_config(suggestion_model="my-own")
    await llm.ask(1, "q")
    assert _used("kiro-cli") == "my-own"
    agent("kiro-cli", "exit 1")
    agent("claude", CLAUDE)
    await llm.ask(1, "q")
    assert "--model" not in (tmp_path / "claude.args").read_text()  # it doesn't know Kiro's names
    monkeypatch.setattr(settings, "LOCAL_AI", "claude")
    await llm.ask(1, "q")
    assert _used("claude") == "my-own"
