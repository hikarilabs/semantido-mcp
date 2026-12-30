import pytest
from langgraph.runtime import Runtime

from semantic_agent import prompts
from semantic_agent.context import Context, get_context
from semantic_agent.tools import get_tools


@pytest.mark.parametrize("name", ["planner", "executor", "executor_task", "responder"])
def test_every_template_loads(name: str) -> None:
    assert prompts.load(name).strip()


def test_render_fails_loudly_on_a_missing_value() -> None:
    with pytest.raises(KeyError):
        prompts.render("planner", tools="-", past_steps="-")  # no `remaining`


async def test_tool_catalog_lists_each_tools_first_description_line() -> None:
    catalog = prompts.format_tools(await get_tools())
    assert catalog == '- calculator: Evaluate an arithmetic expression exactly, e.g. "17 * 23".'
    assert prompts.format_tools([]) == "(none available)"


def test_missing_context_falls_back_to_defaults() -> None:
    assert get_context(Runtime(context=None)) == Context()
    assert get_context(Runtime(context=Context(user_id="u1"))).user_id == "u1"
