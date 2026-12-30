"""The MCP client adapter: tool loading, calls, errors, caching, naming and HTTP auth."""

import asyncio
import json
import logging
import socket
from collections.abc import AsyncIterator, Callable
from contextlib import suppress

import pytest
from fastmcp import Client, FastMCP
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier

from semantic_agent.settings import get_settings
from semantic_agent.tools import get_mcp_instructions, get_tools, mcp
from tests.fixtures.tool_server import INSTRUCTIONS, calculator

real_connect = mcp.connect  # captured before the autouse fixture swaps it
UNREACHABLE = "http://127.0.0.1:9/mcp"  # nothing listens on port 9


def configure(monkeypatch: pytest.MonkeyPatch, servers: dict, **env: str) -> None:
    monkeypatch.setenv("MCP_SERVERS", json.dumps(servers))
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    mcp.clear_cache()


async def test_server_tools_become_langchain_tools() -> None:
    [tool] = await get_tools()

    assert tool.name == "calculator"
    assert tool.description.startswith("Evaluate an arithmetic expression exactly")
    assert tool.args["expression"]["type"] == "string"
    assert tool.metadata == {"mcp_server": "tools", "mcp_tool": "calculator"}
    assert await tool.ainvoke({"expression": "17 * 23"}) == "391"


async def test_tool_errors_come_back_as_text_for_the_model() -> None:
    [tool] = await get_tools()
    assert await tool.ainvoke({"expression": "1 / 0"}) == "Error: division by zero"


async def test_several_servers_get_prefixed_tool_names(
    monkeypatch: pytest.MonkeyPatch, approve: Callable[..., None]
) -> None:
    configure(
        monkeypatch, {"maths": {"url": "http://a.test/mcp"}, "spare": {"url": "http://b.test/mcp"}}
    )
    approve("maths", "spare")
    assert [tool.name for tool in await get_tools()] == ["maths_calculator", "spare_calculator"]
    assert await get_mcp_instructions() == {"maths": INSTRUCTIONS, "spare": INSTRUCTIONS}


async def test_server_instructions_are_kept_for_the_executor_prompt() -> None:
    assert await get_mcp_instructions() == {"tools": INSTRUCTIONS}


async def test_tool_lists_are_cached_until_the_ttl_runs_out(
    monkeypatch: pytest.MonkeyPatch, tool_server: FastMCP
) -> None:
    connections = 0

    def counting_connect(_server: object) -> Client:
        nonlocal connections
        connections += 1
        return Client(tool_server)

    monkeypatch.setattr(mcp, "connect", counting_connect)
    await get_tools()
    await get_tools()
    assert connections == 1

    configure(monkeypatch, {"tools": {"url": "http://tools.test/mcp"}}, MCP_TOOLS_TTL_SECONDS="0")
    await get_tools()
    await get_tools()
    assert connections == 3


async def test_an_unreachable_server_is_skipped_not_fatal(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(mcp, "connect", real_connect)
    configure(monkeypatch, {"tools": {"url": UNREACHABLE}}, MCP_TIMEOUT_SECONDS="2")

    with caplog.at_level(logging.ERROR):
        assert await get_tools() == []

    assert "MCP server 'tools' at http://127.0.0.1:9/mcp is unavailable" in caplog.text


async def test_a_server_that_goes_away_mid_run_returns_an_error_to_the_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    [tool] = await get_tools()  # listed while the server was up
    monkeypatch.setattr(mcp, "connect", lambda _server: Client(UNREACHABLE, init_timeout=2))

    result = await tool.ainvoke({"expression": "1 + 1"})

    assert result == "Error: the 'tools' tool server could not be reached."


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
async def http_server_url() -> AsyncIterator[str]:
    """A FastMCP server over real HTTP that only accepts the bearer token 'right-token'."""
    server = FastMCP(
        "http-tools",
        tools=[calculator],
        auth=StaticTokenVerifier(tokens={"right-token": {"client_id": "agent", "scopes": []}}),
    )
    port = _free_port()
    task = asyncio.create_task(
        server.run_async(transport="http", host="127.0.0.1", port=port, show_banner=False)
    )
    url = f"http://127.0.0.1:{port}/mcp"
    for _ in range(200):
        with suppress(Exception):
            sock = socket.create_connection(("127.0.0.1", port), timeout=0.1)
            sock.close()
            break
        await asyncio.sleep(0.05)
    yield url
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


async def test_calls_a_real_http_server_with_its_bearer_token(
    monkeypatch: pytest.MonkeyPatch, http_server_url: str
) -> None:
    monkeypatch.setattr(mcp, "connect", real_connect)

    configure(monkeypatch, {"tools": {"url": http_server_url, "token": "right-token"}})
    [tool] = await get_tools()
    assert await tool.ainvoke({"expression": "2 ** 10 - 24"}) == "1000"

    configure(monkeypatch, {"tools": {"url": http_server_url, "token": "wrong-token"}})
    assert await get_tools() == []
