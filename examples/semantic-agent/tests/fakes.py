"""Scripted chat models: return queued replies in order and record every prompt they receive."""

from itertools import count
from typing import Any

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatResult
from pydantic import Field

_call_ids = count(1)


class ScriptedChatModel(GenericFakeChatModel):
    calls: list[list[BaseMessage]] = Field(default_factory=list)

    def bind_tools(self, tools: Any, **kwargs: Any) -> "ScriptedChatModel":
        # Tool schemas are ignored: the script decides which tool calls come back. This also
        # makes with_structured_output() work, since it is built on bind_tools().
        return self

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        self.calls.append(list(messages))
        return super()._generate(messages, *args, **kwargs)


def tool_call_reply(name: str, args: dict[str, Any]) -> AIMessage:
    """A model reply that calls one tool."""
    return AIMessage(
        content="", tool_calls=[{"name": name, "args": args, "id": f"call_{next(_call_ids)}"}]
    )


def plan_reply(*steps: str) -> AIMessage:
    """What a model returns for with_structured_output(Plan)."""
    return tool_call_reply("Plan", {"steps": list(steps)})
