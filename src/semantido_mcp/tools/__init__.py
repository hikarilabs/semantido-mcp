"""The tools agents call. Each module registers its own and returns their names."""

from typing import Any

from fastmcp import FastMCP

from semantido_mcp.context import ServerContext
from semantido_mcp.tools import period, query, schema


def register(server: FastMCP, context: ServerContext, *, reads: Any, queries: Any) -> set[str]:
    """Add every tool. `reads` and `queries` are the scope checks for reading the layer and for
    running queries (None when callers aren't checked)."""
    return {
        *schema.register(server, context, auth=reads),
        *period.register(server, context, auth=reads),
        *query.register(server, context, reads=reads, queries=queries),
    }
