"""Finding and reading the layer: list_tables, search_schema and describe_table."""

from typing import Any

from fastmcp import FastMCP

from semantido_mcp.context import ServerContext
from semantido_mcp.tools.annotations import READ_ONLY


def register(server: FastMCP, context: ServerContext, *, auth: Any) -> set[str]:
    catalog = context.catalog

    async def list_tables() -> list[dict[str, Any]]:
        """List tables: what a row means, its business concept, time axis and default filters."""
        return catalog.summaries()

    async def search_schema(query: str, limit: int = 8) -> list[dict[str, Any]]:
        """Find tables, columns and business concepts for business terms such as "client exposure".

        Matches names, synonyms, example values, concepts and descriptions; best match first.
        """
        return catalog.search(query, limit=max(1, min(limit, 25)))

    async def describe_table(table: str) -> str:
        """Everything needed to query one table correctly. Call it for each table before querying.

        Columns with meanings, rules and example values; joins with cardinality; the time axis;
        default filters; columns that can't be queried; and the business concepts involved.
        """
        return catalog.describe(context.known_table(table))

    tools = (list_tables, search_schema, describe_table)
    for tool in tools:
        server.tool(tool, annotations=READ_ONLY, auth=auth)
    return {tool.__name__ for tool in tools}
