"""Context only: no database set, so no run_query and no connection, but the same context and
checks. A host runs the SQL that check_query returns with its own database tool."""

import sqlite3
from pathlib import Path

import pytest
from fastmcp import FastMCP

from semantido_mcp import server as server_module
from semantido_mcp.errors import StartupError
from semantido_mcp.server import build_server
from semantido_mcp.settings import Settings
from tests.conftest import MODELS
from tests.helpers import call, read, tool_names_and_instructions
from tests.test_tools import FAN_OUT, TOOLS


async def test_offers_context_and_checks_but_not_run_query(context_server: FastMCP) -> None:
    tools, guidance = await tool_names_and_instructions(context_server)
    assert tools == TOOLS - {"run_query"}
    assert "This server doesn't run queries" in guidance
    assert (
        "check_query with one sqlite SELECT that aggregates in SQL, then run the SQL it returns"
        in guidance
    )


def test_never_connects_to_a_database(
    context_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(url: str) -> None:
        raise AssertionError(f"context-only server connected to {url}")

    monkeypatch.setattr(server_module, "create_readonly_engine", refuse)
    build_server(context_settings)


async def test_describe_table_says_check_query_adds_the_filters(context_server: FastMCP) -> None:
    text = (await call(context_server, "describe_table", table="trades")).content[0].text
    assert "Default filters: status <> 'CANCELLED'. check_query adds them to your SQL" in text
    assert "applied automatically" not in text


async def test_checked_sql_runs_against_the_real_database(
    context_server: FastMCP, demo_db: Path
) -> None:
    checked = (await call(context_server, "check_query", sql="SELECT COUNT(*) FROM trades")).data
    assert checked["allowed"] is True
    with sqlite3.connect(demo_db) as connection:
        assert connection.execute(checked["sql"]).fetchall() == [(153,)]

    refused = (await call(context_server, "check_query", sql=FAN_OUT)).data
    assert refused["allowed"] is False


async def test_resolve_period_works_without_the_datas_range(context_server: FastMCP) -> None:
    data = (await call(context_server, "resolve_period", table="trades", period="last month")).data
    assert (data["data_from"], data["data_through"]) == (None, None)
    assert data["period"]["filter"] == "trade_date BETWEEN '2026-11-01' AND '2026-11-30'"
    assert any("No database is connected here" in note for note in data["notes"])
    assert any("Use these filters in your SQL" in note for note in data["notes"])


async def test_without_a_dialect_it_checks_generic_sql() -> None:
    server = build_server(Settings(_env_file=None, models=MODELS))
    _, guidance = await tool_names_and_instructions(server)
    assert "for a SQL database" in guidance
    checked = (await call(server, "check_query", sql="SELECT COUNT(*) FROM trades")).data
    assert checked["allowed"] is True
    text = (await call(server, "describe_table", table="trades")).content[0].text
    assert "- SQL dialect: not set (generic SQL)." in text


def test_an_unknown_dialect_stops_start_up() -> None:
    with pytest.raises(StartupError, match="can't parse 'klingon' SQL: sqlglot has no such"):
        build_server(Settings(_env_file=None, models=MODELS, dialect="klingon"))


async def test_a_sqlalchemy_dialect_name_works_too() -> None:
    server = build_server(Settings(_env_file=None, models=MODELS, dialect="postgresql"))
    checked = (await call(server, "check_query", sql="SELECT COUNT(*) FROM trades")).data
    assert checked["allowed"] is True


async def test_resources_need_no_database(context_server: FastMCP) -> None:
    assert "## Database Entities (4 tables)" in await read(context_server, "semantido://layer")
