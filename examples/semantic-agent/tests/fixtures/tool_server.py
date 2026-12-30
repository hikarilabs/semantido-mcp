"""A stand-in MCP server, served in memory to the agent's MCP client.

It speaks real MCP, so tests cover the client adapter. Its calculator is a test double; the
agent's own calculator is a local tool (semantic_agent/tools/local.py), tested in
test_local_tools.py.
"""

import ast
import asyncio
import operator
from functools import cache

from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError

from semantic_agent.tools.pinning import Snapshot

_OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
}


def calculator(expression: str) -> str:
    """Evaluate an arithmetic expression exactly, e.g. "17 * 23".

    Test double: numbers with + - * / ** only.
    """

    def evaluate(node: ast.expr) -> int | float:
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in _OPERATORS:
            return _OPERATORS[type(node.op)](evaluate(node.left), evaluate(node.right))
        raise ToolError(f"unsupported expression: {expression!r}")

    try:
        return str(evaluate(ast.parse(expression, mode="eval").body))
    except ZeroDivisionError as exc:
        raise ToolError("division by zero") from exc


INSTRUCTIONS = "Use calculator for all arithmetic."


def build_tool_server() -> FastMCP:
    return FastMCP("test-tools", instructions=INSTRUCTIONS, tools=[calculator])


@cache
def stand_in_snapshot() -> Snapshot:
    """The stand-in's definitions as it serves them: what the unit tests' mcp.lock.json approves.

    Synchronous, so its first call must come before any event loop runs (conftest calls it at
    import); later calls return the cached snapshot.
    """

    async def fetch() -> Snapshot:
        async with Client(build_tool_server()) as client:
            return Snapshot.of(await client.list_tools(), client.instructions, client.server_info)

    return asyncio.run(fetch())
