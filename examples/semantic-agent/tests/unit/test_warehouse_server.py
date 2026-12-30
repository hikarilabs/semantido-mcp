"""evals/warehouse_server.py: the raw schema, served read-only, for the "before" runs."""

import sqlite3
from pathlib import Path

import pytest
from fastmcp import Client

from evals import warehouse_server
from evals.warehouse_server import build_server
from semantic_agent.tools import pinning

LOCK = Path(__file__).parents[2] / "mcp.lock.json"


@pytest.fixture
def database(tmp_path: Path) -> Path:
    path = tmp_path / "markets.db"
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE trades (trade_id INTEGER PRIMARY KEY, status TEXT, notional NUMERIC)"
        )
        connection.executemany(
            "INSERT INTO trades VALUES (?, ?, ?)",
            [(i, "CANCELLED" if i % 50 == 0 else "NEW", 1_000_000) for i in range(1, 251)],
        )
        connection.execute("CREATE TABLE trade_legs (leg_id INTEGER PRIMARY KEY, trade_id INTEGER)")
    return path


async def test_it_serves_the_bare_schema(database: Path) -> None:
    async with Client(build_server(database)) as client:
        assert (await client.call_tool("list_tables", {})).data == ["trade_legs", "trades"]
        ddl = (await client.call_tool("describe_table", {"table": "trades"})).data

    assert ddl.startswith("CREATE TABLE trades (trade_id INTEGER PRIMARY KEY, status TEXT")


async def test_it_runs_any_select_unchecked(database: Path) -> None:
    sql = "SELECT COUNT(*) AS trades, SUM(notional) AS notional FROM trades"  # cancelled included
    async with Client(build_server(database)) as client:
        result = (await client.call_tool("run_query", {"sql": sql})).data

    assert result == {
        "columns": ["trades", "notional"],
        "rows": [[250, 250_000_000]],
        "truncated": False,
    }


async def test_rows_are_capped(database: Path) -> None:
    async with Client(build_server(database)) as client:
        result = (await client.call_tool("run_query", {"sql": "SELECT * FROM trades"})).data

    assert len(result["rows"]) == warehouse_server.MAX_ROWS
    assert result["truncated"] is True


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        ("DELETE FROM trades", "attempt to write a readonly database"),
        ("SELECT 1; SELECT 2", "You can only execute one statement at a time"),
        ("SELECT * FROM positions", "no such table: positions"),
    ],
)
async def test_it_writes_nothing_and_explains_refusals(
    database: Path, sql: str, message: str
) -> None:
    async with Client(build_server(database)) as client:
        result = await client.call_tool("run_query", {"sql": sql}, raise_on_error=False)
        [count] = (
            await client.call_tool("run_query", {"sql": "SELECT COUNT(*) FROM trades"})
        ).data["rows"][0]

    assert result.is_error
    assert message in result.content[0].text
    assert count == 250


async def test_long_queries_are_stopped(database: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(warehouse_server, "TIMEOUT_SECONDS", 0.05)
    forever = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT MAX(i) FROM n"
    async with Client(build_server(database)) as client:
        result = await client.call_tool("run_query", {"sql": forever}, raise_on_error=False)

    assert result.is_error
    assert "The query ran longer than 0.05 s." in result.content[0].text


async def test_unknown_tables_list_the_real_ones(database: Path) -> None:
    async with Client(build_server(database)) as client:
        result = await client.call_tool("describe_table", {"table": "Trades"}, raise_on_error=False)

    assert result.is_error
    assert "There's no table called 'Trades'. Tables: trade_legs, trades." in result.content[0].text


def test_a_missing_database_is_refused(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="make demo-db"):
        build_server(tmp_path / "nowhere.db")


async def test_the_shipped_lock_approves_it(database: Path) -> None:
    async with Client(build_server(database)) as client:
        served = pinning.Snapshot.of(await client.list_tools(), client.instructions)

    drift = pinning.Drift("warehouse", served, pinning.read_lock(LOCK).get("warehouse"))

    assert not drift, pinning.review(drift)
