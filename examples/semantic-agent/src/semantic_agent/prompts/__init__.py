"""Prompt templates are the Markdown files next to this module; `$name` placeholders are filled at
call time. Keeping them as files makes prompt changes reviewable diffs, separate from code."""

from collections.abc import Mapping, Sequence
from functools import cache
from importlib.resources import files
from string import Template

from langchain_core.tools import BaseTool

from semantic_agent.state import StepResult


@cache
def load(name: str) -> str:
    """Raw text of `<name>.md`."""
    return files(__name__).joinpath(f"{name}.md").read_text(encoding="utf-8")


def render(name: str, **values: object) -> str:
    """Fill a template. A missing value raises KeyError rather than shipping a broken prompt."""
    return Template(load(name)).substitute(values)


def format_steps(steps: Sequence[StepResult]) -> str:
    if not steps:
        return "(none yet)"
    return "\n".join(
        f"{number}. {item['step']}\n   Result: {item['result']}"
        for number, item in enumerate(steps, start=1)
    )


def format_tools(tools: Sequence[BaseTool]) -> str:
    """One line per tool: its name and the first line of its description."""
    if not tools:
        return "(none available)"
    return "\n".join(
        f"- {tool.name}: {(tool.description.strip().splitlines() or [''])[0]}" for tool in tools
    )


def format_guidance(instructions: Mapping[str, str]) -> str:
    """One bullet per MCP server that sent usage instructions."""
    if not instructions:
        return "(none)"
    return "\n".join(f"- {server}: {text.strip()}" for server, text in instructions.items())


def format_memories(memories: Sequence[str]) -> str:
    return "\n".join(f"- {memory}" for memory in memories) if memories else "(nothing stored)"
