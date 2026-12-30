"""What the tools, resources and prompt share: one layer, its guard and, optionally, a database."""

import asyncio
from dataclasses import dataclass

from fastmcp.exceptions import ToolError
from semantido.lint import Finding
from sqlalchemy import Engine
from sqlalchemy.exc import DBAPIError

from semantido_mcp.access import audit
from semantido_mcp.layer.catalog import Catalog
from semantido_mcp.settings import Settings
from semantido_mcp.sql.database import QueryTimeout, Rows, fetch
from semantido_mcp.sql.guard import GuardedQuery, QueryRejected, SqlGuard


@dataclass(frozen=True)
class ServerContext:
    settings: Settings
    catalog: Catalog
    guard: SqlGuard
    findings: list[Finding]
    """What semantido's linter said about the layer: warnings only, since errors stop the start."""
    engine: Engine | None = None
    """None means context only: no run_query, and nothing connects to a database."""

    @property
    def runs_queries(self) -> bool:
        return self.engine is not None

    @property
    def dialect(self) -> str:
        """The SQL dialect as tool descriptions name it."""
        return self.catalog.dialect or "SQL"

    def known_table(self, table: str) -> str:
        if (name := self.catalog.table_key(table)) is None:
            raise ToolError(
                f"unknown table {table!r}; tables: {', '.join(self.catalog.table_names())}"
            )
        return name

    async def execute(self, sql: str, limit: int) -> tuple[GuardedQuery, Rows]:
        """Guard, then run, one query; every problem becomes a ToolError the agent can act on."""
        if self.engine is None:  # unreachable: run_query only exists when there's a database
            raise ToolError("this server has no database; use check_query")
        try:
            guarded = self.guard.check(sql, limit=limit)
        except QueryRejected as exc:
            audit.note(outcome="refused", reason=str(exc))
            raise ToolError(f"Query refused: {exc}") from exc
        audit.note(sql=guarded.sql, tables=guarded.tables, applied_filters=guarded.applied_filters)
        try:
            rows = await asyncio.to_thread(
                fetch,
                self.engine,
                guarded.sql,
                limit=limit,
                timeout_seconds=self.settings.query_timeout_seconds,
            )
        except QueryTimeout as exc:
            raise ToolError(f"Query {exc}: filter or aggregate more.") from exc
        except DBAPIError as exc:
            raise ToolError(f"Database error: {exc.orig}") from exc
        audit.note(rows=len(rows.rows))
        return guarded, rows
