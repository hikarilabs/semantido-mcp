"""The agent's own tools: small, stateless helpers that hold no secrets and ship with the agent.

They run in-process, so they need no server, token or approval in mcp.lock.json. Anything that
needs credentials, data or its own dependencies (such as the semantic layer) belongs on an MCP
server instead. Errors come back as `Error: ...` text, the same as from MCP tools.
"""

from datetime import date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from langchain_core.tools import tool

from semantic_agent.services.calculator import evaluate, format_number
from semantic_agent.settings import get_settings


@tool
def calculator(expression: str) -> str:
    """Evaluate an arithmetic expression exactly, e.g. "(17 * 23) / 4" or "2 ** 10 - 24".

    Supports numbers, parentheses and + - * / // % **. Use it for any arithmetic rather than
    working it out in your head.
    """
    try:
        return format_number(evaluate(expression))
    except (ValueError, ArithmeticError) as exc:
        return f"Error: {exc}"


@tool
def current_time(timezone: str = "UTC") -> str:
    """Return the current date and time in an IANA timezone such as "Europe/London".

    Defaults to UTC.
    """
    try:
        now = datetime.now(ZoneInfo(timezone))
    except (ZoneInfoNotFoundError, ValueError):
        return f"Error: unknown timezone {timezone!r}; use an IANA name like 'Europe/London'"
    today = get_settings().clock_today
    if today is not None:  # a frozen calendar for demos; the time of day still moves
        now = now.replace(year=today.year, month=today.month, day=today.day)
    return now.strftime("%A %d %B %Y, %H:%M %Z")


@tool
def days_between(start: date, end: date) -> int:
    """Count the days from `start` to `end`, given as ISO dates like "2026-12-25".

    Negative when `end` is before `start`.
    """
    return (end - start).days
