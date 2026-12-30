"""Responder: writes the reply from the conversation and this turn's step results."""

from typing import Any

from langchain_core.messages import SystemMessage
from langgraph.runtime import Runtime
from langgraph.types import Overwrite

from semantic_agent import models, prompts
from semantic_agent.context import Context, get_context
from semantic_agent.memory import recall
from semantic_agent.state import State


async def respond(state: State, runtime: Runtime[Context]) -> dict[str, Any]:
    ctx = get_context(runtime)
    system = prompts.render(
        "responder",
        past_steps=prompts.format_steps(state.past_steps),
        memories=prompts.format_memories(await recall(runtime.store, ctx.user_id)),
    )
    reply = await models.get_chat_model(ctx.model).ainvoke([SystemMessage(system), *state.messages])
    # Clear the per-turn scratchpad so the next turn on this thread starts clean.
    # Overwrite bypasses the append reducer on past_steps.
    return {"messages": [reply], "plan": [], "past_steps": Overwrite([])}
