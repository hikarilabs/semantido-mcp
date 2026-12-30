"""Conditional-edge functions: pure functions of state, with no I/O and no model calls."""

from typing import Literal

from semantic_agent.state import State


def after_plan(state: State) -> Literal["act", "respond"]:
    """Run the next step while the planner has work left; otherwise answer."""
    return "act" if state.plan else "respond"
