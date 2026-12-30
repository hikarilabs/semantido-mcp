"""The one place chat models are built, so provider swaps, timeouts and retries change here only."""

from functools import lru_cache

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel

from semantic_agent.settings import get_settings


def get_chat_model(spec: str) -> BaseChatModel:
    """Chat model for a `provider:model` spec such as "anthropic:claude-sonnet-5-5".

    Tests swap this function for scripted fakes, so call it through the module
    (`models.get_chat_model(...)`) instead of importing the name.
    """
    settings = get_settings()
    return _build(spec, settings.llm_timeout_seconds, settings.llm_max_retries)


@lru_cache(maxsize=16)
def _build(spec: str, timeout: float, max_retries: int) -> BaseChatModel:
    # Cached so each model's HTTP client and connection pool are reused across runs.
    return init_chat_model(spec, timeout=timeout, max_retries=max_retries)
