"""The executor: a create_agent tool loop that carries out one plan step at a time."""

from typing import Any

from langchain.agents import create_agent
from langchain.agents.middleware import ModelCallLimitMiddleware, ToolCallLimitMiddleware
from langgraph.graph.state import CompiledStateGraph

from semantic_agent import models, prompts
from semantic_agent.agents.middleware import log_tool_calls
from semantic_agent.context import Context
from semantic_agent.tools import get_mcp_instructions, get_tools

# A data step can take search -> describe (x2) -> query -> fix and re-query -> answer.
MAX_MODEL_CALLS_PER_STEP = 10
MAX_TOOL_CALLS_PER_STEP = 12


async def build_executor(model: str) -> CompiledStateGraph[Any, Context, Any, Any]:
    """Build the executor for one step. Cheap to rebuild; MCP tools are cached after first load."""
    guidance = prompts.format_guidance(await get_mcp_instructions())
    return create_agent(
        model=models.get_chat_model(model),
        tools=await get_tools(),
        system_prompt=prompts.render("executor", server_guidance=guidance),
        middleware=[
            # Stop a step that loops on the model; the planner sees the partial outcome.
            ModelCallLimitMiddleware(run_limit=MAX_MODEL_CALLS_PER_STEP, exit_behavior="end"),
            # Refuse tool calls past the limit but let the model wrap up.
            ToolCallLimitMiddleware(run_limit=MAX_TOOL_CALLS_PER_STEP, exit_behavior="continue"),
            log_tool_calls,
        ],
        context_schema=Context,
        name="executor",
    )
