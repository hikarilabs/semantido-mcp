"""MCP client: the executor's tools come from the external servers in MCP_SERVERS.

- Each server's tool list and usage instructions are cached for MCP_TOOLS_TTL_SECONDS, then
  fetched again, so tools the server adds or changes show up without restarting the agent.
- Every list fetched is checked against the approved definitions in mcp.lock.json first
  (pinning.py): by default, a new or changed tool, or changed instructions, stays out of the
  prompt until someone approves it.
- A server that can't be reached is logged and skipped (and retried on the next call): the agent
  answers without those tools instead of failing the run.
- Every tool call opens its own short-lived session. Calls stay independent, and stateless
  servers can sit behind a load balancer without sticky sessions.
"""

import logging
import time
from dataclasses import dataclass
from typing import Any

from fastmcp import Client
from langchain_core.tools import BaseTool, StructuredTool
from mcp.types import ContentBlock, TextContent, Tool

from semantic_agent.settings import MCPServer, get_settings
from semantic_agent.tools import pinning

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Loaded:
    expires: float
    tools: list[BaseTool]
    instructions: str | None


_cache: dict[str, _Loaded] = {}


def connect(server: MCPServer) -> Client:
    """A client for one server. Tests swap this for an in-memory connection."""
    timeout = get_settings().mcp_timeout_seconds
    token = server.token.get_secret_value() if server.token else None
    return Client(server.url, auth=token, timeout=timeout, init_timeout=timeout)


async def get_mcp_tools() -> list[BaseTool]:
    """Tools from every reachable server in MCP_SERVERS."""
    return [tool for loaded in await _load_all() for tool in loaded.tools]


async def get_mcp_instructions() -> dict[str, str]:
    """Each reachable server's own usage instructions (sent when the client connects)."""
    servers = get_settings().mcp_servers
    loaded = await _load_all()
    return {
        name: entry.instructions
        for name, entry in zip(servers, loaded, strict=True)
        if entry.instructions
    }


async def fetch(server: MCPServer) -> pinning.Snapshot:
    """Everything a server serves right now, approved or not, to check or approve it."""
    async with connect(server) as client:
        tools = await client.list_tools()
        return pinning.Snapshot.of(tools, client.instructions, client.server_info)


def clear_cache() -> None:
    """Forget fetched tool lists, e.g. after changing MCP_SERVERS in tests."""
    _cache.clear()
    pinning.clear_reports()


async def _load_all() -> list[_Loaded]:
    servers = get_settings().mcp_servers
    return [await _load(name, server, prefix=len(servers) > 1) for name, server in servers.items()]


async def _load(name: str, server: MCPServer, *, prefix: bool) -> _Loaded:
    key = f"{name}|{server.url}|{prefix}"
    cached = _cache.get(key)
    if cached and cached.expires > time.monotonic():
        return cached
    try:
        async with connect(server) as client:
            listed = await client.list_tools()
            instructions = client.instructions
    except Exception as exc:
        logger.error(
            "MCP server %r at %s is unavailable; continuing without it: %s", name, server.url, exc
        )
        return _Loaded(0.0, [], None)
    listed, instructions = pinning.allowed(name, listed, instructions)
    tools = [_adapt(name, server, tool, prefix=prefix) for tool in listed]
    ttl = get_settings().mcp_tools_ttl_seconds
    _cache[key] = loaded = _Loaded(time.monotonic() + ttl, tools, instructions)
    logger.info("Loaded %d tools from MCP server %r", len(tools), name)
    return loaded


def _adapt(server_name: str, server: MCPServer, tool: Tool, *, prefix: bool) -> BaseTool:
    """Wrap one MCP tool as a LangChain tool whose result (or error) is text for the model."""

    async def call(**arguments: Any) -> str:
        try:
            async with connect(server) as client:
                result = await client.call_tool(tool.name, arguments, raise_on_error=False)
        except Exception as exc:
            logger.error("Calling %s on MCP server %r failed: %s", tool.name, server_name, exc)
            return f"Error: the {server_name!r} tool server could not be reached."
        text = _text(result.content)
        return f"Error: {text}" if result.is_error else text

    return StructuredTool(
        name=f"{server_name}_{tool.name}" if prefix else tool.name,
        description=tool.description or tool.title or tool.name,
        args_schema=tool.input_schema,  # the server's JSON schema, passed through as-is
        coroutine=call,
        metadata={"mcp_server": server_name, "mcp_tool": tool.name},
    )


def _text(content: list[ContentBlock]) -> str:
    parts = [
        block.text if isinstance(block, TextContent) else f"[{block.type} content omitted]"
        for block in content
    ]
    return "\n".join(parts) or "(no output)"
