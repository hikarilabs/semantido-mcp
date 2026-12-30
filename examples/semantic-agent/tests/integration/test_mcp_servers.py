"""Checks the real servers in MCP_SERVERS (env or .env) are reachable, answering, and serving
the tool definitions approved in mcp.lock.json.

Start semantido-mcp first (`make demo` in its folder), then `pytest -m integration`.
"""

import json

import pytest
from dotenv import load_dotenv
from langchain_core.tools import BaseTool

from semantic_agent.settings import get_settings
from semantic_agent.tools import get_mcp_tools, mcp, pinning

pytestmark = pytest.mark.integration


async def tools_by_server_tool_name() -> dict[str, BaseTool]:
    load_dotenv()
    if not get_settings().mcp_servers:
        pytest.skip("set MCP_SERVERS to point at running servers")
    return {tool.metadata["mcp_tool"]: tool for tool in await get_mcp_tools()}


async def test_every_configured_server_answers() -> None:
    load_dotenv()
    servers = set(get_settings().mcp_servers)
    if not servers:
        pytest.skip("set MCP_SERVERS to point at running servers")

    reachable = {tool.metadata["mcp_server"] for tool in await get_mcp_tools()}

    missing = servers - reachable
    assert not missing, (
        f"no tools from {sorted(missing)}: is each one up, with this token, and are its tools "
        "approved in mcp.lock.json (make check-tools)?"
    )


async def test_every_configured_server_serves_what_was_approved() -> None:
    load_dotenv()
    settings = get_settings()
    if not settings.mcp_servers:
        pytest.skip("set MCP_SERVERS to point at running servers")
    if settings.mcp_tool_pinning == "off":
        pytest.skip("MCP_TOOL_PINNING is off")
    approved = pinning.read_lock(settings.mcp_tools_lock)

    differences = []
    for name, server in settings.mcp_servers.items():
        try:
            served = await mcp.fetch(server)
        except Exception as exc:
            differences.append(f"{name}: unreachable ({exc})")
            continue
        drift = pinning.Drift(name, served, approved.get(name))
        if drift:
            differences.append(f"{name}: {drift.summary()}")

    assert not differences, (
        f"{differences} differ from {settings.mcp_tools_lock}: review with make check-tools, "
        "approve with make approve-tools"
    )


async def test_semantido_mcp_runs_a_guarded_query() -> None:
    tools = await tools_by_server_tool_name()
    if "run_query" not in tools:
        pytest.skip("no approved run_query: semantido-mcp with a database isn't configured")

    result = json.loads(await tools["run_query"].ainvoke({"sql": "SELECT COUNT(*) FROM trades"}))

    assert result["rows"][0][0] > 0
    assert result["applied_filters"] == {"trades": ["status <> 'CANCELLED'"]}


async def test_semantido_mcp_checks_sql_without_running_it() -> None:
    tools = await tools_by_server_tool_name()
    if "check_query" not in tools:
        pytest.skip("no approved check_query: semantido-mcp isn't configured")

    checked = json.loads(await tools["check_query"].ainvoke({"sql": "SELECT COUNT(*) FROM trades"}))
    refused = json.loads(
        await tools["check_query"].ainvoke(
            {
                "sql": "SELECT SUM(t.notional) FROM trades t "
                "JOIN trade_legs l ON l.trade_id = t.trade_id"
            }
        )
    )

    assert checked["allowed"] is True
    assert "status <> 'CANCELLED'" in checked["sql"]
    assert refused["allowed"] is False
    assert "one-to-many" in refused["reason"]
