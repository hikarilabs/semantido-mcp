"""Graph state. Callers see `InputState` / `OutputState`; nodes work on `State`."""

import operator
from dataclasses import dataclass, field
from typing import Annotated, TypedDict

from langchain_core.messages import AnyMessage, HumanMessage
from langgraph.graph.message import add_messages


class StepResult(TypedDict):
    """One executed plan step. A plain dict, so every checkpointer can serialize it."""

    step: str
    result: str


@dataclass(kw_only=True)
class InputState:
    """What callers send: the conversation so far."""

    messages: Annotated[list[AnyMessage], add_messages] = field(default_factory=list)


@dataclass(kw_only=True)
class OutputState:
    """What callers get back: the conversation including the new reply."""

    messages: Annotated[list[AnyMessage], add_messages] = field(default_factory=list)


@dataclass(kw_only=True)
class State(InputState):
    """Working state for one thread."""

    plan: list[str] = field(default_factory=list)
    """Steps still to run this turn. Rewritten by `plan`, emptied by `respond`."""

    past_steps: Annotated[list[StepResult], operator.add] = field(default_factory=list)
    """This turn's scratchpad. Appended by `act`, cleared by `respond`."""

    @property
    def question(self) -> str:
        """Text of the latest user message."""
        for message in reversed(self.messages):
            if isinstance(message, HumanMessage):
                return message.text
        return ""
