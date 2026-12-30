import json
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

import pytest
from fastmcp import Client, FastMCP
from langchain_core.messages import AIMessage
from langchain_core.tools import BaseTool

from semantic_agent import models, tools
from semantic_agent.context import Context
from semantic_agent.settings import Settings, get_settings
from semantic_agent.tools import local, mcp, pinning
from tests.fakes import ScriptedChatModel
from tests.fixtures.tool_server import build_tool_server, stand_in_snapshot

MAIN_MODEL = "fake:main"  # planner + responder
EXECUTOR_MODEL = "fake:executor"

ScriptModels = Callable[..., tuple[ScriptedChatModel, ScriptedChatModel]]

stand_in_snapshot()  # computed now, before any event loop runs


@pytest.fixture(autouse=True)
def tool_server(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[FastMCP | None]:
    """Unit tests reach one MCP server, "tools", served in memory by a stand-in.

    Tool pinning is enforced, against a lock that approves the stand-in as it is served. The
    agent's local tools are hidden, so these tests see the MCP path alone; the `local_tools`
    fixture brings them back. Integration tests are left alone: real MCP_SERVERS, lock and tools.
    """
    get_settings.cache_clear()
    mcp.clear_cache()
    if request.node.get_closest_marker("integration"):
        yield None
    else:
        server = build_tool_server()
        lock = tmp_path / "mcp.lock.json"
        pinning.write_lock(lock, {"tools": stand_in_snapshot()})
        monkeypatch.setitem(Settings.model_config, "env_file", None)  # a developer's .env
        monkeypatch.setenv("MCP_SERVERS", json.dumps({"tools": {"url": "http://tools.test/mcp"}}))
        monkeypatch.setenv("MCP_TOOL_PINNING", "enforce")
        monkeypatch.setenv("MCP_TOOLS_LOCK", str(lock))
        monkeypatch.delenv("CLOCK_TODAY", raising=False)
        monkeypatch.setattr(mcp, "connect", lambda _server: Client(server))
        monkeypatch.setattr(tools, "LOCAL_TOOLS", [])
        monkeypatch.setattr(tools, "_reported_clashes", set())
        yield server
    get_settings.cache_clear()
    mcp.clear_cache()


@pytest.fixture
def local_tools(monkeypatch: pytest.MonkeyPatch) -> list[BaseTool]:
    """The agent's own tools, back in the executor's list."""
    restored = [local.calculator, local.current_time, local.days_between]
    monkeypatch.setattr(tools, "LOCAL_TOOLS", restored)
    return restored


@pytest.fixture
def approve() -> Callable[..., None]:
    """approve("maths", "spare") makes the lock approve the stand-in under those server names."""

    def write(*names: str) -> None:
        snapshot = stand_in_snapshot()
        pinning.write_lock(get_settings().mcp_tools_lock, dict.fromkeys(names, snapshot))

    return write


@pytest.fixture
def context() -> Context:
    return Context(
        user_id="test-user", model=MAIN_MODEL, executor_model=EXECUTOR_MODEL, max_steps=3
    )


@pytest.fixture
def script_models(monkeypatch: pytest.MonkeyPatch) -> ScriptModels:
    """Route models.get_chat_model to scripted fakes.

    script_models(main=[...], executor=[...]) returns (main_fake, executor_fake); each fake
    replies with its script in order and records the messages it was sent in `.calls`.
    """
    fakes: dict[str, ScriptedChatModel] = {}

    def install(
        *, main: Iterable[AIMessage] = (), executor: Iterable[AIMessage] = ()
    ) -> tuple[ScriptedChatModel, ScriptedChatModel]:
        fakes[MAIN_MODEL] = ScriptedChatModel(messages=iter(list(main)))
        fakes[EXECUTOR_MODEL] = ScriptedChatModel(messages=iter(list(executor)))
        return fakes[MAIN_MODEL], fakes[EXECUTOR_MODEL]

    monkeypatch.setattr(models, "get_chat_model", lambda spec: fakes[spec])
    return install
