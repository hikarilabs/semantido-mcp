"""Checking and running SQL: check_query, and run_query when there's a database."""

from typing import Any

from fastmcp import FastMCP

from semantido_mcp.access import audit
from semantido_mcp.context import ServerContext
from semantido_mcp.sql.guard import QueryRejected
from semantido_mcp.tools.annotations import READ_ONLY

REFUSALS = (
    "restricted columns, the database clock, double counting across a one-to-many join, "
    "unknown tables"
)


def register(server: FastMCP, context: ServerContext, *, reads: Any, queries: Any) -> set[str]:
    settings, dialect, runs_queries = context.settings, context.dialect, context.runs_queries

    async def check_query(sql: str) -> dict[str, Any]:
        try:
            guarded = context.guard.check(sql, limit=settings.max_rows)
        except QueryRejected as exc:
            audit.note(outcome="refused", reason=str(exc))
            return {
                "allowed": False,
                "reason": str(exc),
                "sql": None,
                "tables": [],
                "applied_filters": {},
            }
        audit.note(sql=guarded.sql, tables=guarded.tables, applied_filters=guarded.applied_filters)
        return {
            "allowed": True,
            "reason": None,
            "sql": guarded.sql,
            "tables": guarded.tables,
            "applied_filters": guarded.applied_filters,
        }

    async def run_query(sql: str, max_rows: int = 100) -> dict[str, Any]:
        cap = max(1, min(max_rows, settings.max_rows))
        guarded, result = await context.execute(sql, cap + 1)
        row_count, truncated = min(len(result.rows), cap), len(result.rows) > cap
        audit.note(rows=row_count, truncated=truncated)
        return {
            "columns": result.columns,
            "rows": result.rows[:cap],
            "row_count": row_count,
            "truncated": truncated,
            "applied_filters": guarded.applied_filters,
        }

    server.tool(
        check_query,
        annotations=READ_ONLY,
        auth=reads,
        description=(
            f"Check one {dialect} SELECT without running it. Returns allowed=true with the SQL "
            "run_query would run (default filters added, row cap), the tables it reads and the "
            "filters applied; or allowed=false with the reason it's refused "
            f"({REFUSALS})."
            if runs_queries
            else f"Check one {dialect} SELECT before you run it with your own database tool. "
            "Returns allowed=true with the SQL to run (default filters added, at most "
            f"{settings.max_rows} rows), the tables it reads and the filters applied; or "
            f"allowed=false with the reason it's refused ({REFUSALS}). This server doesn't run "
            "queries."
        ),
    )
    if runs_queries:
        server.tool(
            run_query,
            annotations=READ_ONLY,
            auth=queries,
            description=(
                f"Run one read-only {dialect} SELECT and return its rows "
                f"(at most {settings.max_rows}). "
                "Default filters are applied for you and listed in applied_filters. Queries that "
                "touch restricted columns, read the database clock (use resolve_period for "
                "relative dates), or would double count across a one-to-many join are refused "
                "with the reason."
            ),
        )
    return {"check_query", "run_query"} if runs_queries else {"check_query"}
