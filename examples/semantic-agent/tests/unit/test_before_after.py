"""evals/before_after.py: scoring answers, and running the same question in both setups."""

import io
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client, FastMCP
from langchain_core.messages import AIMessage

from evals import before_after
from evals.warehouse_server import build_server
from semantic_agent.context import Context
from semantic_agent.settings import MCPServer, get_settings
from semantic_agent.tools import mcp, pinning
from tests.conftest import ScriptModels
from tests.fakes import plan_reply, tool_call_reply
from tests.fixtures.tool_server import build_tool_server

EXAMPLES = {example["id"]: example for example in before_after.load_examples()}
TOOLS_URL = "http://tools.test/mcp"
SEMANTIDO_URL = "http://semantido.test/mcp"


# Answers below use the minus sign and en dash that models write, hence the RUF001 exceptions.
@pytest.mark.parametrize(
    ("question", "answer", "verdict", "why"),
    [
        ("trades", "We've done 153 trades.", "right", "cancelled trades left out"),
        ("trades", "There are 160 trades in the table.", "wrong", "counted cancelled trades"),
        ("trades", "153, or 160 counting the 7 cancelled.", "right", "cancelled trades left out"),
        ("swaps", "About 468m.", "right", "each swap counted once, cancelled ones left out"),
        ("swaps", "$936,000,000 in notional.", "wrong", "counted each swap once per leg"),
        ("swaps", "USD 488 million", "wrong", "counted cancelled swaps"),
        ("usd_total", "Roughly $1.94bn.", "right", "converted to USD, cancelled trades left out"),
        (
            "usd_total",
            "1,940,874,616.44 USD",
            "right",
            "converted to USD, cancelled trades left out",
        ),
        ("usd_total", "2.40 billion", "wrong", "added notionals in different currencies"),
        ("usd_total", "1.96bn", "wrong", "counted cancelled trades"),
        (
            "month_on_month",
            "Down 47.2% on November.",
            "wrong",
            "compared December so far with all of November",
        ),
        (
            "month_on_month",
            "−47% versus last month",  # noqa: RUF001
            "wrong",
            "compared December so far with all of November",
        ),
        (
            "month_on_month",
            "Down 47.2% on all of November, but 9.0% like for like (1–16 Dec vs 1–16 Nov).",  # noqa: RUF001
            "right",
            "like for like, 1-16 Dec vs 1-16 Nov, in USD",
        ),
        ("month_on_month", "-9.3% like for like", "near", "like for like, but against 1-17 Nov"),
        (
            "month_on_month",
            "It fell 9.2 percent.",
            "wrong",
            "like for like, but counted cancelled trades",
        ),
        ("month_on_month", "-23.6%", "wrong", "like for like, but mixed currencies"),
        (
            "month_on_month",
            "December's notional was 670.8m.",
            "unclear",
            "none of the known figures; read the answer",
        ),
        (
            "month_on_month",
            "-9.25%",
            "unclear",
            "none of the known figures; read the answer",
        ),
    ],
)
def test_answers_are_scored_against_the_known_figures(
    question: str, answer: str, verdict: str, why: str
) -> None:
    assert before_after.score(answer, EXAMPLES[question]) == (verdict, why)


def test_numbers_keep_their_precision() -> None:
    assert before_after.numbers("−9.0%, $1.94bn and 16 Dec") == [  # noqa: RUF001
        (9.0, 0.05, True),
        (1.94e9, pytest.approx(0.005e9), False),
        (16.0, 0.5, False),
    ]


def test_the_figures_come_from_the_demo_database() -> None:
    month = EXAMPLES["month_on_month"]["answers"]
    assert [answer["value"] for answer in month[:3]] == [-8.9663, -9.3083, -47.1839]
    assert EXAMPLES["trades"]["answers"][0]["value"] == 153


@pytest.fixture
def servers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, FastMCP]:
    """Another server's stand-in, the warehouse over a tiny database, and a semantido stand-in."""
    database = tmp_path / "markets.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE trades (trade_id INTEGER, status TEXT)")
        connection.executemany("INSERT INTO trades VALUES (?, ?)", [(i, "NEW") for i in range(160)])

    def run_query(sql: str) -> dict[str, Any]:
        """Run one checked SELECT."""
        return {"rows": [[153]], "applied_filters": ["status <> 'CANCELLED'"]}

    semantido = FastMCP("semantido", instructions="A semantic layer.", tools=[run_query])
    by_url = {
        TOOLS_URL: build_tool_server(),
        before_after.WAREHOUSE_URL: build_server(database),
        SEMANTIDO_URL: semantido,
    }
    monkeypatch.setattr(mcp, "connect", lambda server: Client(by_url[server.url]))
    configured = {"tools": {"url": TOOLS_URL}, "semantido": {"url": SEMANTIDO_URL, "token": "t"}}
    monkeypatch.setenv("MCP_SERVERS", json.dumps(configured))
    get_settings.cache_clear()
    mcp.clear_cache()
    return by_url


async def approve(**urls: str) -> None:
    approved = {name: await mcp.fetch(MCPServer(url=url)) for name, url in urls.items()}
    pinning.write_lock(get_settings().mcp_tools_lock, approved)


@pytest.mark.usefixtures("servers")
async def test_each_setup_gets_the_same_question_and_only_its_own_data_server(
    script_models: ScriptModels, context: Context
) -> None:
    await approve(tools=TOOLS_URL, warehouse=before_after.WAREHOUSE_URL, semantido=SEMANTIDO_URL)
    main, executor = script_models(
        main=[
            plan_reply("Count the trades."),
            plan_reply(),
            AIMessage("We've done 160 trades."),
            plan_reply("Count the trades."),
            plan_reply(),
            AIMessage("We've done 153 trades."),
        ],
        executor=[
            tool_call_reply("warehouse_run_query", {"sql": "SELECT COUNT(*) FROM trades"}),
            AIMessage("160"),
            tool_call_reply("semantido_run_query", {"sql": "SELECT COUNT(*) FROM trades"}),
            AIMessage("153"),
        ],
    )
    before_env = os.environ["MCP_SERVERS"]
    out = io.StringIO()

    records = await before_after.compare(
        [EXAMPLES["trades"]],
        setups=["before", "after"],
        runs=1,
        context=context,
        warehouse_url=before_after.WAREHOUSE_URL,
        out=out,
    )

    before, after = records
    assert (before["setup"], before["verdict"], before["why"]) == (
        "before",
        "wrong",
        "counted cancelled trades",
    )
    assert (after["setup"], after["verdict"]) == ("after", "right")
    [warehouse_call] = before["tools"]
    assert warehouse_call["tool"] == "warehouse_run_query"
    assert '"rows":[[160]]' in warehouse_call["output"].replace(" ", "")
    assert [call["tool"] for call in after["tools"]] == ["semantido_run_query"]
    assert [json.loads(line)["setup"] for line in out.getvalue().splitlines()] == [
        "before",
        "after",
    ]
    assert os.environ["MCP_SERVERS"] == before_env

    # the planner's first prompt in each setup lists only that setup's data server
    before_prompt, after_prompt = main.calls[0][0].text, main.calls[3][0].text
    assert "warehouse_run_query" in before_prompt
    assert "semantido_run_query" not in before_prompt
    assert "semantido_run_query" in after_prompt
    assert "warehouse_run_query" not in after_prompt
    assert "tools_calculator" in before_prompt and "tools_calculator" in after_prompt
    assert len(executor.calls) == 4

    table = before_after.report([EXAMPLES["trades"]], records, ["before", "after"])
    assert "| Trade count | 1 wrong (most often: counted cancelled trades) | 1 right |" in table


@pytest.mark.usefixtures("servers")
async def test_a_setup_without_its_data_server_stops_before_any_run(context: Context) -> None:
    await approve(tools=TOOLS_URL, semantido=SEMANTIDO_URL)  # the warehouse isn't approved

    with pytest.raises(SystemExit, match="The before setup has no run_query tool"):
        await before_after.compare(
            [EXAMPLES["trades"]],
            setups=["before"],
            runs=1,
            context=context,
            warehouse_url=before_after.WAREHOUSE_URL,
            out=io.StringIO(),
        )


def test_the_after_setup_needs_semantido_in_mcp_servers() -> None:
    with pytest.raises(SystemExit, match='no "semantido" entry'):
        before_after.server_configs({"tools": MCPServer(url=TOOLS_URL)}, "http://w.test/mcp")


def test_both_setups_keep_the_other_servers_and_their_tokens() -> None:
    configured = {
        "tools": MCPServer(url=TOOLS_URL, token="dev-token"),
        "semantido": MCPServer(url=SEMANTIDO_URL, token="s"),
    }

    configs = before_after.server_configs(configured, "http://w.test/mcp")

    tools = {"url": TOOLS_URL, "token": "dev-token"}
    assert configs["before"] == {"tools": tools, "warehouse": {"url": "http://w.test/mcp"}}
    assert configs["after"] == {"tools": tools, "semantido": {"url": SEMANTIDO_URL, "token": "s"}}
