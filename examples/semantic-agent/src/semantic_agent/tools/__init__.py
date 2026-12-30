"""Tools the executor can call.

- Local tools (`local.py`): the calculator and the clock, small stateless helpers that ship with
  the agent and run in-process.
- MCP tools (`mcp.py`): everything the servers in MCP_SERVERS serve, such as semantido-mcp's
  semantic layer, once their definitions are approved in mcp.lock.json (`pinning.py`).

A server tool named like a local one is left out, so the model never sees two tools with one name.
"""

import logging

from langchain_core.tools import BaseTool

from semantic_agent.tools.local import calculator, current_time, days_between
from semantic_agent.tools.mcp import get_mcp_instructions, get_mcp_tools

logger = logging.getLogger(__name__)

LOCAL_TOOLS: list[BaseTool] = [calculator, current_time, days_between]

_reported_clashes: set[str] = set()


async def get_tools() -> list[BaseTool]:
    """Local tools followed by tools from the configured MCP servers."""
    local = {tool.name for tool in LOCAL_TOOLS}
    served = await get_mcp_tools()
    for name in sorted({tool.name for tool in served} & local - _reported_clashes):
        _reported_clashes.add(name)
        logger.warning(
            "An MCP server serves a tool named %r, like a local tool; leaving the server's out.",
            name,
        )
    return [*LOCAL_TOOLS, *(tool for tool in served if tool.name not in local)]


__all__ = ["LOCAL_TOOLS", "get_mcp_instructions", "get_mcp_tools", "get_tools"]
