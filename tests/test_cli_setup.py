"""Tests for unified LLM_* config, dynamic Postgres port selection, `unpack install --harness`, and `unpack server setup`."""

from __future__ import annotations

import os
from pathlib import Path

from cryptography.fernet import Fernet

from cli.main import _cmd_install, build_parser
from cli.server_setup import (
    build_server_env,
    dispatch_server_command,
    parse_env_file,
    pick_postgres_port,
    write_env_file,
)
from server.app.config import Settings
from server.app.llm.client import GoogleGenAIClient, get_llm_client, set_llm_client
from server.app.llm.kiro_cli import KiroCLIClient


def test_pick_postgres_port_uses_5432_when_free_and_falls_back_only_on_conflict():
    assert pick_postgres_port(5432, port_in_use_fn=lambda _p: False) == 5432
    assert pick_postgres_port(5432, port_in_use_fn=lambda p: p == 5432) == 5433
    assert pick_postgres_port(5432, port_in_use_fn=lambda p: p in (5432, 5433)) == 5434
    assert pick_postgres_port(5432, port_in_use_fn=lambda _p: True, existing_container_port=5433) == 5433


def test_build_and_write_server_env_kiro_and_gemini(tmp_path: Path):
    env_path = tmp_path / ".env"
    kiro_vals = build_server_env(harness="kiro", postgres_port=5433)
    assert kiro_vals["LLM_BACKEND"] == "kiro"
    assert kiro_vals["LLM_MODEL"] == "claude-haiku-4.5"
    assert kiro_vals["LLM_EFFORT"] == "low"
    assert kiro_vals["LLM_API_KEY"] == ""
    assert kiro_vals["POSTGRES_PORT"] == "5433"
    assert kiro_vals["DATABASE_URL"] == "postgresql+asyncpg://unpack:unpackpass@localhost:5433/unpack"
    assert len(kiro_vals["SESSION_SECRET"]) >= 32
    Fernet(kiro_vals["TOKEN_ENCRYPTION_KEY"].encode("ascii"))

    write_env_file(env_path, kiro_vals)
    parsed = parse_env_file(env_path)
    assert parsed["LLM_MODEL"] == "claude-haiku-4.5"
    assert parsed["POSTGRES_PORT"] == "5433"

    # Re-running same harness without --model preserves custom LLM_MODEL & LLM_EFFORT from .env
    custom_existing = {**parsed, "LLM_MODEL": "claude-sonnet-4", "LLM_EFFORT": "medium"}
    rerun_kiro = build_server_env(harness="kiro", postgres_port=5433, existing=custom_existing)
    assert rerun_kiro["LLM_BACKEND"] == "kiro"
    assert rerun_kiro["LLM_MODEL"] == "claude-sonnet-4"
    assert rerun_kiro["LLM_EFFORT"] == "medium"

    # Explicit --model flag still overrides existing LLM_MODEL
    override_kiro = build_server_env(
        harness="kiro",
        postgres_port=5433,
        model="claude-opus-4",
        existing=custom_existing,
    )
    assert override_kiro["LLM_MODEL"] == "claude-opus-4"

    # Re-running preserves valid secrets while switching harness cleanly resets model to new backend default
    gemini_vals = build_server_env(
        harness="gemini",
        postgres_port=5432,
        api_key="test-key-123",
        existing=custom_existing,
    )
    assert gemini_vals["LLM_BACKEND"] == "gemini"
    assert gemini_vals["LLM_MODEL"] == "gemini-3.1-flash-lite"
    assert gemini_vals["LLM_API_KEY"] == "test-key-123"
    assert gemini_vals["SESSION_SECRET"] == kiro_vals["SESSION_SECRET"]
    assert gemini_vals["TOKEN_ENCRYPTION_KEY"] == kiro_vals["TOKEN_ENCRYPTION_KEY"]


def test_cli_server_setup_env_only_writes_valid_env(tmp_path: Path, monkeypatch):
    env_path = tmp_path / ".env"
    monkeypatch.setattr("cli.server_setup.find_running_unpack_postgres_port", lambda: None)
    monkeypatch.setattr("cli.server_setup.is_port_in_use", lambda port, host="127.0.0.1": port == 5432)

    parser = build_parser()
    args = parser.parse_args(
        ["server", "setup", "--harness", "kiro", "--env-only", "--env-file", str(env_path), "--project-dir", str(tmp_path)]
    )
    rc = dispatch_server_command(args)
    assert rc == 0
    assert env_path.is_file()
    mode = os.stat(env_path).st_mode & 0o777
    assert mode == 0o600
    parsed = parse_env_file(env_path)
    assert parsed["POSTGRES_PORT"] == "5433"
    assert parsed["LLM_BACKEND"] == "kiro"
    assert parsed["LLM_MODEL"] == "claude-haiku-4.5"


def test_cli_install_harness_kiro_installs_client_watcher_only(tmp_path: Path, monkeypatch):
    captured: dict[str, object] = {}

    def _fake_install(**kwargs: object) -> dict[str, object]:
        captured.update(kwargs)
        return {"config_path": tmp_path / "kiro.json", "service_path": tmp_path / "svc", "started": False, "note": ""}

    monkeypatch.setattr("cli.main.install_watcher_service", _fake_install)
    parser = build_parser()
    args = parser.parse_args(["install", "--harness", "kiro", "--server", "http://remote.example:8000", "--no-start"])
    rc = _cmd_install(args)
    assert rc == 0
    assert captured["server_url"] == "http://remote.example:8000"
    assert captured["start_service"] is False
    assert not (tmp_path / ".env").exists()


def test_unified_settings_defaults_to_kiro_claude_haiku_4_5(monkeypatch):
    fresh = Settings(_env_file=None)
    assert fresh.LLM_BACKEND == "kiro"
    assert fresh.LLM_MODEL == "claude-haiku-4.5"
    assert fresh.ANALYSIS_ENABLED is True

    set_llm_client(None)
    monkeypatch.setattr("server.app.config.settings.LLM_BACKEND", "kiro")
    assert isinstance(get_llm_client(), KiroCLIClient)
    monkeypatch.setattr("server.app.config.settings.LLM_BACKEND", "gemini")
    assert isinstance(get_llm_client(), GoogleGenAIClient)


def test_env_model_switching_and_per_tier_overrides(monkeypatch):
    from server.app.llm.client import model_order

    monkeypatch.setattr("server.app.config.settings.LLM_MODEL", "claude-sonnet-4")
    monkeypatch.setattr("server.app.config.settings.LLM_MODEL_TURN", "")
    monkeypatch.setattr("server.app.config.settings.LLM_MODEL_SESSION", "")
    monkeypatch.setattr("server.app.config.settings.LLM_MODEL_REPO", "")
    monkeypatch.setattr("server.app.config.settings.LLM_MODEL_FALLBACK", "claude-haiku-4.5")

    assert model_order("kiro_turn") == ["claude-sonnet-4", "claude-haiku-4.5"]
    assert model_order("session_collate") == ["claude-sonnet-4", "claude-haiku-4.5"]
    assert model_order("repo_synthesis") == ["claude-sonnet-4", "claude-haiku-4.5"]

    # Optional per-tier override in .env
    monkeypatch.setattr("server.app.config.settings.LLM_MODEL_TURN", "claude-haiku-4.5")
    monkeypatch.setattr("server.app.config.settings.LLM_MODEL_REPO", "claude-opus-4")
    assert model_order("kiro_turn") == ["claude-haiku-4.5"]
    assert model_order("session_collate") == ["claude-sonnet-4", "claude-haiku-4.5"]
    assert model_order("repo_synthesis") == ["claude-opus-4", "claude-haiku-4.5"]

