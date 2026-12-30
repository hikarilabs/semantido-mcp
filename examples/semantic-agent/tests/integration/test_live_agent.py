"""Live runs against the models in Context().

Deselected by default. The calculator is a local tool, so these need only the provider key:
set it, then `pytest -m integration`.
"""

import os

import pytest
from dotenv import load_dotenv
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from semantic_agent.context import Context
from semantic_agent.graph import build_graph

pytestmark = pytest.mark.integration

PROVIDER_KEYS = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "google_genai": "GOOGLE_API_KEY",
}


@pytest.fixture
async def live_context() -> Context:
    load_dotenv()
    context = Context(user_id="integration-test")
    providers = {spec.split(":", 1)[0] for spec in (context.model, context.executor_model)}
    keys = [PROVIDER_KEYS.get(provider, f"{provider.upper()}_API_KEY") for provider in providers]
    missing = [key for key in keys if not os.getenv(key)]
    if missing:
        pytest.skip(f"set {', '.join(sorted(missing))} to run live tests")
    return context


async def test_uses_the_calculator_for_arithmetic(live_context: Context) -> None:
    app = build_graph().compile(checkpointer=InMemorySaver())

    result = await app.ainvoke(
        {"messages": [HumanMessage("What is 1234 * 5678?")]},
        {"configurable": {"thread_id": "live-1"}},
        context=live_context,
    )

    assert "7006652" in result["messages"][-1].text.replace(",", "")
