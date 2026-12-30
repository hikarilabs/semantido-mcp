import pytest

from semantic_agent import models
from semantic_agent.settings import get_settings


def test_builds_provider_models_with_process_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")  # construction only; nothing is called
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "12")
    monkeypatch.setenv("LLM_MAX_RETRIES", "4")
    get_settings.cache_clear()
    models._build.cache_clear()

    model = models.get_chat_model("anthropic:claude-haiku-5-5")

    assert type(model).__name__ == "ChatAnthropic"
    assert model.default_request_timeout == 12
    assert model.max_retries == 4
    assert models.get_chat_model("anthropic:claude-haiku-5-5") is model  # client reused
