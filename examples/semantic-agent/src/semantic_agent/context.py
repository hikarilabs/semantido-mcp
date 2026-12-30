"""Per-run settings: passed as `context=` to invoke/stream, or stored on an Agent Server assistant.

Process-wide settings (timeouts, MCP servers) live in `settings.py`; data that changes during a
run lives in `state.py`; data that outlives a conversation lives in the store (`memory/`).
"""

from dataclasses import dataclass

from langgraph.runtime import Runtime


@dataclass(kw_only=True)
class Context:
    """Fixed for the duration of one run. Nodes read it through `Runtime[Context]`."""

    user_id: str = "anonymous"
    """Who the run is for. Scopes long-term memory in the store."""

    model: str = "anthropic:claude-sonnet-5-5"
    """Planner and responder model, as a `provider:model` spec for `init_chat_model`."""

    executor_model: str = "anthropic:claude-haiku-5-5"
    """Model for the tool-calling executor loop."""

    max_steps: int = 5
    """Most plan steps executed per user turn before the agent answers with what it has."""


def get_context(runtime: Runtime[Context]) -> Context:
    """The run's context, or the defaults when the caller passed none.

    LangGraph turns a dict context into `Context` for you, but leaves it as None when no
    context was given at all.
    """
    return runtime.context if runtime.context is not None else Context()
