"""Planner: returns the steps still needed, or none when it's time to answer."""

import logging
from typing import Any, cast

from langchain_core.messages import SystemMessage
from langgraph.runtime import Runtime

from semantic_agent import models, prompts
from semantic_agent.context import Context, get_context
from semantic_agent.schemas import Plan
from semantic_agent.state import State
from semantic_agent.tools import get_tools

logger = logging.getLogger(__name__)


async def plan(state: State, runtime: Runtime[Context]) -> dict[str, Any]:
    ctx = get_context(runtime)
    remaining = ctx.max_steps - len(state.past_steps)
    if remaining <= 0:
        logger.warning("Step budget of %d used up; answering with what we have", ctx.max_steps)
        return {"plan": []}

    system = prompts.render(
        "planner",
        tools=prompts.format_tools(await get_tools()),
        past_steps=prompts.format_steps(state.past_steps),
        remaining=remaining,
    )
    planner = models.get_chat_model(ctx.model).with_structured_output(Plan)
    result = cast(Plan, await planner.ainvoke([SystemMessage(system), *state.messages]))
    return {"plan": result.steps[:remaining]}
