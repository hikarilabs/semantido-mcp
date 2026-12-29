"""Talking to a server through a real MCP client, in memory or over HTTP."""

import asyncio
import json
import socket
import urllib.error
import urllib.request
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

from fastmcp import Client, FastMCP

from semantido_mcp.server import build_server
from semantido_mcp.settings import Settings


async def call(server: FastMCP, tool: str, **arguments: Any):
    async with Client(server) as client:
        return await client.call_tool(tool, arguments, raise_on_error=False)


async def read(server: FastMCP, uri: str) -> str:
    async with Client(server) as client:
        contents = await client.read_resource(uri)
    return contents[0].text


async def tool_names_and_instructions(server: FastMCP) -> tuple[set[str], str]:
    async with Client(server) as client:
        tools = {tool.name for tool in await client.list_tools()}
        return tools, client.instructions or ""


# Real HTTP ------------------------------------------------------------------------------------

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # localhost, no proxy


def http_get(url: str) -> tuple[int, dict]:
    try:
        with _opener.open(url, timeout=2) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, {}
    except OSError:
        return 0, {}


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@asynccontextmanager
async def serving(settings: Settings) -> AsyncIterator[str]:
    """The server over real HTTP on a free local port; yields its base URL."""
    port = free_port()
    task = asyncio.create_task(
        build_server(settings.model_copy(update={"port": port})).run_async(
            transport="http", host="127.0.0.1", port=port, stateless_http=True, show_banner=False
        )
    )
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(200):
            if (await asyncio.to_thread(http_get, f"{url}/health"))[0] == 200:
                break
            await asyncio.sleep(0.05)
        yield url
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


def audit_records(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def log_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")
