"""The agent's own tools: the calculator and the clock, run in-process."""

import json
import logging
from collections.abc import Callable

import pytest
from fastmcp import Client
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

from semantic_agent.context import Context
from semantic_agent.graph import build_graph
from semantic_agent.services.calculator import evaluate, format_number
from semantic_agent.settings import get_settings
from semantic_agent.tools import get_tools, mcp
from semantic_agent.tools.local import calculator, current_time, days_between
from tests.conftest import ScriptModels
from tests.fakes import plan_reply, tool_call_reply


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("17 * 23", 391),
        ("2 ** 10 - 24", 1000),
        ("(1 + 2) * 3 / 2", 4.5),
        ("-7 // 2", -4),
        ("7 % 3", 1),
        ("0.1 + 0.2", pytest.approx(0.3)),
    ],
)
def test_evaluates_arithmetic(expression: str, expected: float) -> None:
    assert evaluate(expression) == expected


@pytest.mark.parametrize(
    "expression",
    [
        "__import__('os').system('ls')",
        "x + 1",
        "True + 1",
        "2 ** 1000",
        "1 if 1 else 2",
        "1 +",
        "9" * 250,
    ],
)
def test_rejects_anything_but_plain_arithmetic(expression: str) -> None:
    with pytest.raises(ValueError):
        evaluate(expression)


def test_formats_numbers_for_humans() -> None:
    assert format_number(6.0) == "6"
    assert format_number(0.1 + 0.2) == "0.3"
    assert format_number(391) == "391"


@pytest.mark.parametrize("expression", ["(-8) ** 0.5", "2 * (-8) ** 0.5", "((-8) ** 0.5) ** 2"])
def test_a_result_that_is_not_a_real_number_is_an_error(expression: str) -> None:
    with pytest.raises(ValueError, match="isn't a real number"):
        evaluate(expression)
    assert calculator.invoke({"expression": expression}) == "Error: the result isn't a real number"


def test_the_calculator_returns_results_and_errors_as_text() -> None:
    assert calculator.invoke({"expression": "10 / 4"}) == "2.5"
    assert calculator.invoke({"expression": "1 / 0"}) == "Error: division by zero"
    assert calculator.invoke({"expression": "open('x')"}).startswith("Error: unsupported syntax")


def test_the_clock_tools() -> None:
    assert current_time.invoke({}).endswith("UTC")
    assert current_time.invoke({"timezone": "Mars/Olympus_Mons"}) == (
        "Error: unknown timezone 'Mars/Olympus_Mons'; use an IANA name like 'Europe/London'"
    )
    assert days_between.invoke({"start": "2026-12-17", "end": "2026-12-25"}) == 8
    assert days_between.invoke({"start": "2026-12-25", "end": "2026-12-17"}) == -8


def test_clock_today_freezes_the_date_but_not_the_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLOCK_TODAY", "2026-12-17")
    get_settings.cache_clear()

    now = current_time.invoke({"timezone": "Europe/London"})

    assert now.startswith("Thursday 17 December 2026, ")
    assert now.endswith(" GMT")


def configure(monkeypatch: pytest.MonkeyPatch, servers: dict[str, dict[str, str]]) -> None:
    monkeypatch.setenv("MCP_SERVERS", json.dumps(servers))
    get_settings.cache_clear()
    mcp.clear_cache()


async def test_a_server_tool_named_like_a_local_one_is_left_out(
    local_tools: list[BaseTool], caplog: pytest.LogCaptureFixture
) -> None:
    # The stand-in server also serves a "calculator", unprefixed as the only server.
    with caplog.at_level(logging.WARNING):
        first = await get_tools()
        await get_tools()

    assert first == local_tools
    assert caplog.text.count("serves a tool named 'calculator', like a local tool") == 1


async def test_prefixed_server_tools_sit_beside_the_local_ones(
    local_tools: list[BaseTool],
    monkeypatch: pytest.MonkeyPatch,
    approve: Callable[..., None],
) -> None:
    configure(
        monkeypatch, {"maths": {"url": "http://a.test/mcp"}, "spare": {"url": "http://b.test/mcp"}}
    )
    approve("maths", "spare")

    names = [tool.name for tool in await get_tools()]

    assert names == [
        "calculator",
        "current_time",
        "days_between",
        "maths_calculator",
        "spare_calculator",
    ]


@pytest.mark.usefixtures("local_tools")
async def test_the_calculator_works_with_every_server_down(
    script_models: ScriptModels, context: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp, "connect", lambda _server: Client("http://127.0.0.1:9/mcp"))
    main, executor = script_models(
        main=[plan_reply("Calculate 17 * 23."), plan_reply(), AIMessage("17 * 23 = 391.")],
        executor=[tool_call_reply("calculator", {"expression": "17 * 23"}), AIMessage("391")],
    )
    app = build_graph().compile(checkpointer=InMemorySaver(), store=InMemoryStore())

    result = await app.ainvoke(
        {"messages": [HumanMessage("What is 17 * 23?")]},
        {"configurable": {"thread_id": "local-1"}},
        context=context,
    )

    assert result["messages"][-1].text == "17 * 23 = 391."
    assert [m.text for m in executor.calls[1] if isinstance(m, ToolMessage)] == ["391"]
    planner_prompt = main.calls[0][0].text
    assert "calculator" in planner_prompt
    assert "(none available)" not in planner_prompt


def test_an_empty_clock_today_means_the_real_date(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLOCK_TODAY", "")
    get_settings.cache_clear()

    assert get_settings().clock_today is None
