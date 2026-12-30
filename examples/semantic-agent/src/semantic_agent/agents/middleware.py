"""Custom middleware for create_agent loops.

Prebuilt ones (call limits, retries, fallbacks, PII, human-in-the-loop, summarization) come from
`langchain.agents.middleware`; put your own here.
"""

import logging
import time
from collections.abc import Awaitable, Callable

from langchain.agents.middleware import ToolCallRequest, wrap_tool_call
from langchain_core.messages import ToolMessage
from langgraph.types import Command

logger = logging.getLogger(__name__)


@wrap_tool_call
async def log_tool_calls(
    request: ToolCallRequest,
    handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]],
) -> ToolMessage | Command:
    """Log each tool call's name and duration. Async-only: run the graph with ainvoke/astream."""
    name = request.tool_call["name"]
    started = time.perf_counter()
    try:
        return await handler(request)
    finally:
        logger.info("tool %s took %.0f ms", name, (time.perf_counter() - started) * 1000)
