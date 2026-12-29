"""The server over real HTTP with the shared token: auth and the health route."""

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fastmcp import Client

from semantido_mcp.settings import Settings
from tests.conftest import MODELS
from tests.helpers import http_get, serving

TOKEN = "test-token"


@pytest.fixture
async def base_url(demo_db: Path) -> AsyncIterator[str]:
    settings = Settings(
        _env_file=None,
        models=MODELS,
        transport="http",
        token=TOKEN,
        database_url=f"sqlite:///{demo_db}",
    )
    async with serving(settings) as url:
        yield url


async def test_health_reports_the_layer_without_a_token(base_url: str) -> None:
    status, body = await asyncio.to_thread(http_get, f"{base_url}/health")
    assert status == 200
    assert body | {"version": None} == {
        "status": "ok",
        "version": None,
        "database": "sqlite",
        "runs_queries": True,
        "tables": 4,
        "lint_warnings": 0,
        "checks_callers": True,
        "audit": False,
    }


async def test_the_shared_token_gets_every_scope(base_url: str) -> None:
    async with Client(f"{base_url}/mcp", auth=TOKEN) as client:
        tools = {tool.name for tool in await client.list_tools()}
        result = await client.call_tool("run_query", {"sql": "SELECT COUNT(*) AS n FROM trades"})
    assert "run_query" in tools
    assert result.structured_content["rows"] == [[153]]


async def test_queries_need_a_token(base_url: str) -> None:
    for wrong in ("wrong-token", None):
        with pytest.raises(Exception, match=r"error response|401|nauthorized"):
            async with Client(f"{base_url}/mcp", auth=wrong) as client:
                await client.list_tools()


def test_refuses_to_serve_http_publicly_without_auth() -> None:
    with pytest.raises(
        ValueError, match=r"to serve HTTP on '0\.0\.0\.0', set SEMANTIDO_MCP_TOKENS"
    ):
        Settings(_env_file=None, transport="http", host="0.0.0.0")
    Settings(_env_file=None, transport="stdio", host="0.0.0.0")  # stdio doesn't listen
    Settings(_env_file=None, transport="http", host="0.0.0.0", tokens_file="tokens.json")
