"""The "before" for the before-and-after comparison: the same database without a semantic layer.

It gives an agent what most text-to-SQL setups give it: the table definitions (DDL) and a way to
run a SELECT. There are no descriptions, default filters, privacy rules or checks on joins, which
is the point. Use it with demo data only.

It reads the SQLite file from the WAREHOUSE_DB environment variable, or ../../data/markets.db by
default, or from --database (which overrides both). This must be the same file semantido-mcp
serves, so the "before" and "after" setups answer identical SQL over identical rows; `make demo-db`
in the semantido-mcp repository root builds that file.

    make warehouse                               # the Makefile passes WAREHOUSE_DB through
    WAREHOUSE_DB=/path/to/markets.db uv run python -m evals.warehouse_server
    uv run python -m evals.warehouse_server --database /path/to/markets.db

It listens on http://127.0.0.1:8200/mcp, without a token. To try the agent without the layer, put
it in MCP_SERVERS as "warehouse" instead of "semantido"; evals/before_after.py does that for you.
"""

import argparse
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

MAX_ROWS = 200
TIMEOUT_SECONDS = 5.0
# The file semantido-mcp serves too, relative to this example's directory: the repo-root data/
# directory that `make demo-db` writes. Override with WAREHOUSE_DB or --database.
DEFAULT_DATABASE = "../../data/markets.db"
INSTRUCTIONS = (
    "Trading data in a read-only SQLite database. Use list_tables and describe_table to see the "
    "schema, then run_query with one SQLite SELECT."
)


def build_server(database: Path) -> FastMCP:
    """A server over one SQLite file, opened read-only for every call."""
    database = database.resolve()
    if not database.is_file():
        raise FileNotFoundError(
            f"No database at {database}. Build the demo one in semantido-mcp: make demo-db"
        )
    uri = f"{database.as_uri()}?mode=ro"

    def connect() -> sqlite3.Connection:
        connection = sqlite3.connect(uri, uri=True)
        connection.execute("PRAGMA query_only = ON")
        return connection

    def table_names(connection: sqlite3.Connection) -> list[str]:
        rows = connection.execute(
            "SELECT name FROM sqlite_master"
            " WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
        return [name for (name,) in rows]

    server = FastMCP("warehouse", instructions=INSTRUCTIONS)

    @server.tool
    def list_tables() -> list[str]:
        """List the tables in the database."""
        with closing(connect()) as connection:
            return table_names(connection)

    @server.tool
    def describe_table(table: str) -> str:
        """Show the CREATE TABLE statement for one table."""
        with closing(connect()) as connection:
            row = connection.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
            ).fetchone()
            if row is None:
                tables = ", ".join(table_names(connection))
                raise ToolError(f"There's no table called {table!r}. Tables: {tables}.")
            return row[0]

    @server.tool
    def run_query(sql: str) -> dict[str, Any]:
        """Run one SQLite SELECT and return its columns and up to 200 rows."""
        with closing(connect()) as connection:
            deadline = time.monotonic() + TIMEOUT_SECONDS
            connection.set_progress_handler(lambda: time.monotonic() > deadline, 10_000)
            try:
                cursor = connection.execute(sql)
                columns = [column[0] for column in cursor.description or ()]
                rows = cursor.fetchmany(MAX_ROWS + 1)
            except sqlite3.Error as exc:
                if str(exc) == "interrupted":
                    raise ToolError(f"The query ran longer than {TIMEOUT_SECONDS:g} s.") from None
                raise ToolError(f"SQLite refused the query: {exc}") from None
        return {
            "columns": columns,
            "rows": [list(row) for row in rows[:MAX_ROWS]],
            "truncated": len(rows) > MAX_ROWS,
        }

    return server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Serve a database with no semantic layer.")
    parser.add_argument(
        "--database",
        type=Path,
        default=None,
        help="the SQLite file semantido-mcp serves too; overrides WAREHOUSE_DB and the default",
    )
    parser.add_argument("--port", type=int, default=8200)
    args = parser.parse_args(argv)
    database = args.database or Path(os.environ.get("WAREHOUSE_DB") or DEFAULT_DATABASE)
    try:
        server = build_server(database)
    except FileNotFoundError as exc:
        raise SystemExit(str(exc)) from None
    server.run(transport="http", host="127.0.0.1", port=args.port, path="/mcp", show_banner=False)


if __name__ == "__main__":
    main()
