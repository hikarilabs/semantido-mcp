"""semantido-mcp: an MCP server for semantido semantic layers.

Agents get the layer as tools (search, describe, periods, SQL checks) and, when a database is
configured, guarded read-only queries. Hosts get the same content as resources.
"""

from semantido_mcp.__version__ import __version__

__all__ = ["__version__"]
