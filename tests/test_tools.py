"""The tools through a real MCP client connected in memory, on the demo SQLite database."""

import json
import sqlite3
from pathlib import Path

import pytest
from fastmcp import Client, FastMCP

from semantido_mcp.server import build_server
from semantido_mcp.settings import Settings
from tests.helpers import call, tool_names_and_instructions

TOOLS = {
    "list_tables",
    "search_schema",
    "describe_table",
    "resolve_period",
    "check_query",
    "run_query",
}
FAN_OUT = "SELECT SUM(t.notional) FROM trades t JOIN trade_legs l ON l.trade_id = t.trade_id"


async def test_exposes_six_read_only_tools_and_usage_instructions(server: FastMCP) -> None:
    async with Client(server) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
        guidance = client.instructions

    assert set(tools) == TOOLS
    assert all(tool.annotations.read_only_hint for tool in tools.values())
    assert "one read-only sqlite SELECT" in tools["run_query"].description
    assert guidance.startswith(
        "Semantic layer over 4 tables (counterparties, fx_rates, trade_legs, trades) "
        "in a read-only sqlite database."
    )
    assert "describe_table for every table" in guidance
    assert "call resolve_period" in guidance
    assert "run_query with one sqlite SELECT" in guidance
    assert tools["resolve_period"].input_schema["properties"]["compare"]["enum"] == [
        "previous",
        "same_period_last_year",
        "none",
    ]


async def test_instructions_name_the_data_when_described(settings: Settings) -> None:
    described = settings.model_copy(update={"description": "the firm's trading data"})
    _, guidance = await tool_names_and_instructions(build_server(described))
    assert guidance.startswith(
        "Semantic layer over the firm's trading data in a read-only sqlite database."
    )


async def test_list_tables(server: FastMCP) -> None:
    result = await call(server, "list_tables")
    trades = next(row for row in result.structured_content["result"] if row["table"] == "trades")
    assert trades["time_dimension"] == "trade_date"
    assert trades["default_filters"] == ["status <> 'CANCELLED'"]


async def test_search_maps_business_terms_to_the_schema(server: FastMCP) -> None:
    result = await call(server, "search_schema", query="Which clients have the biggest exposure?")
    hits = result.structured_content["result"]
    assert {"table": "counterparties"}.items() <= hits[0].items()
    assert any(hit.get("column") == "notional" and hit["table"] == "trades" for hit in hits)


async def test_describe_table_combines_semantido_context_with_enforced_rules(
    server: FastMCP,
) -> None:
    text = (await call(server, "describe_table", table="trades")).content[0].text
    assert "Never add notionals across currencies" in text  # semantido application rule
    assert "trades.currency = fx_rates.currency AND trades.trade_date" in text  # join
    assert "### `notional` — Notional" in text  # concept block
    assert "#### Enforced by semantido-mcp" in text
    assert "Default filters, applied automatically: status <> 'CANCELLED'" in text
    assert "strftime('%Y-%m', col)" in text
    assert "Relative periods on trade_date" in text

    blocked = (await call(server, "describe_table", table="counterparties")).content[0].text
    assert "Not queryable through this server: relationship_manager_email (confidential)" in blocked


async def test_describe_table_names_the_real_tables_for_an_unknown_one(server: FastMCP) -> None:
    result = await call(server, "describe_table", table="positions")
    assert result.is_error
    assert "unknown table 'positions'; tables: counterparties, fx_rates" in result.content[0].text


async def test_run_query_returns_rows_and_reports_filters(server: FastMCP) -> None:
    result = await call(
        server,
        "run_query",
        sql="SELECT status, COUNT(*) AS trades FROM trades GROUP BY status ORDER BY status",
    )
    data = result.structured_content
    assert data["columns"] == ["status", "trades"]
    assert [row[0] for row in data["rows"]] == ["AMENDED", "NEW"]  # cancelled filtered out
    assert data["applied_filters"] == {"trades": ["status <> 'CANCELLED'"]}
    assert data["truncated"] is False


async def test_run_query_caps_rows(server: FastMCP) -> None:
    result = await call(server, "run_query", sql="SELECT trade_id FROM trades", max_rows=5)
    assert (result.structured_content["row_count"], result.structured_content["truncated"]) == (
        5,
        True,
    )


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        (FAN_OUT, "Query refused: SUM(t.notional) adds up trades values"),
        ("SELECT no_such_column FROM trades", "Database error: no such column: no_such_column"),
        (
            "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) "
            "SELECT COUNT(*) FROM n",
            "Query stopped after 1s",
        ),
    ],
)
async def test_problems_come_back_as_tool_errors_the_agent_can_act_on(
    server: FastMCP, sql: str, message: str
) -> None:
    result = await call(server, "run_query", sql=sql)
    assert result.is_error
    assert message in result.content[0].text


async def test_check_query_returns_the_sql_it_would_run(server: FastMCP) -> None:
    data = (await call(server, "check_query", sql="SELECT COUNT(*) AS n FROM trades")).data
    assert data["allowed"] is True
    assert data["reason"] is None
    assert data["tables"] == ["trades"]
    assert data["applied_filters"] == {"trades": ["status <> 'CANCELLED'"]}
    assert "status <> 'CANCELLED'" in data["sql"]
    assert data["sql"].endswith("LIMIT 200")


async def test_check_query_explains_a_refusal_without_failing(server: FastMCP) -> None:
    result = await call(server, "check_query", sql=FAN_OUT)
    assert not result.is_error
    data = result.structured_content
    assert data["allowed"] is False
    assert "adds up trades values after joining trade_legs" in data["reason"]
    assert data["sql"] is None


async def test_checked_sql_gives_the_right_answer_run_anywhere(
    server: FastMCP, demo_db: Path
) -> None:
    """What a host does in context-only mode: check here, run the returned SQL itself."""
    checked = (await call(server, "check_query", sql="SELECT COUNT(*) FROM trades")).data
    with sqlite3.connect(demo_db) as connection:
        assert connection.execute(checked["sql"]).fetchall() == [(153,)]  # not 160
        assert connection.execute("SELECT COUNT(*) FROM trades").fetchall() == [(160,)]


async def test_resolve_period_gives_like_for_like_filters_from_the_data(server: FastMCP) -> None:
    result = await call(server, "resolve_period", table="trades", period="this month")
    data = result.structured_content
    assert (data["today"], data["data_from"], data["data_through"]) == (
        "2026-12-17",
        "2026-11-02",
        "2026-12-16",  # no trades booked yet today
    )
    assert data["period"] == {
        "label": "December 2026",
        "start": "2026-12-01",
        "end": "2026-12-16",
        "days": 16,
        "filter": "trade_date BETWEEN '2026-12-01' AND '2026-12-16'",
        "complete": False,
    }
    assert data["comparison"]["filter"] == "trade_date BETWEEN '2026-11-01' AND '2026-11-16'"
    assert data["comparison"]["basis"] == "the same days of the previous month"
    assert any("not the whole of November 2026" in note for note in data["notes"])
    assert any("Use these filters in run_query" in note for note in data["notes"])


async def test_period_filters_drop_into_one_comparison_query(server: FastMCP) -> None:
    period = (await call(server, "resolve_period", table="trades", period="mtd")).structured_content
    usd = "t.notional * f.usd_per_unit"
    current = period["period"]["filter"].replace("trade_date", "t.trade_date")
    previous = period["comparison"]["filter"].replace("trade_date", "t.trade_date")
    sql = (
        f"SELECT ROUND(SUM(CASE WHEN {current} THEN {usd} END)) AS dec_usd, "
        f"ROUND(SUM(CASE WHEN {previous} THEN {usd} END)) AS nov_usd, "
        f"ROUND(100.0 * (SUM(CASE WHEN {current} THEN {usd} END) "
        f"/ SUM(CASE WHEN {previous} THEN {usd} END) - 1), 1) AS change_pct "
        "FROM trades t JOIN fx_rates f ON f.currency = t.currency AND f.rate_date = t.trade_date"
    )
    rows = (await call(server, "run_query", sql=sql)).structured_content["rows"]
    assert rows == [[670802265.0, 736872481.0, -9.0]]


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"table": "trade_legs", "period": "this month"}, "trade_legs has no time dimension"),
        ({"table": "positions", "period": "this month"}, "unknown table 'positions'"),
        ({"table": "trades", "period": "next month"}, "can't read the period"),
        ({"table": "trades", "period": "today"}, "has no data yet"),
    ],
)
async def test_resolve_period_errors_say_what_to_do(
    server: FastMCP, arguments: dict[str, str], message: str
) -> None:
    result = await call(server, "resolve_period", **arguments)
    assert result.is_error
    assert message in result.content[0].text


async def test_run_query_refuses_the_database_clock(server: FastMCP) -> None:
    sql = "SELECT COUNT(*) FROM trades WHERE trade_date >= date('now', 'start of month')"
    result = await call(server, "run_query", sql=sql)
    assert result.is_error
    assert "Call resolve_period for relative dates" in result.content[0].text


async def test_results_are_json_for_the_agent(server: FastMCP) -> None:
    result = await call(
        server,
        "run_query",
        sql="SELECT currency, COUNT(*) FROM trades GROUP BY currency ORDER BY currency",
    )
    assert json.loads(result.content[0].text)["columns"] == ["currency", "COUNT(*)"]
