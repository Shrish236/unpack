from server.app.config import Settings


def test_settings_left_blank_in_the_env_file_use_their_defaults(monkeypatch) -> None:
    monkeypatch.setenv("LLM_USD_PER_M_INPUT", "")
    monkeypatch.setenv("WORKER_CONCURRENCY", "")
    s = Settings()
    assert s.LLM_USD_PER_M_INPUT == 1.0 and s.WORKER_CONCURRENCY == 2


def test_ai_needs_an_address_and_a_name() -> None:
    assert any("LLM_BASE_URL" in p for p in Settings(LLM_API_KEY="k", LLM_BASE_URL="").required_problems())
