"""End-to-end runs of the real graph with scripted models. Tool calls go over real MCP to the
in-memory stand-in server (tests/fixtures/tool_server.py): no network, deterministic."""

import importlib.util
import json
from pathlib import Path

import pytest
from fastmcp import Client
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.memory import InMemoryStore

from semantic_agent.context import Context
from semantic_agent.graph import build_graph, graph
from semantic_agent.memory import remember
from semantic_agent.tools import mcp
from tests.conftest import EXECUTOR_MODEL, MAIN_MODEL, ScriptModels
from tests.fakes import plan_reply, tool_call_reply

ROOT = Path(__file__).resolve().parents[2]


def compile_for_test(store: InMemoryStore | None = None) -> CompiledStateGraph:
    return build_graph().compile(checkpointer=InMemorySaver(), store=store or InMemoryStore())


def thread(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}}


async def test_plan_act_respond_round_trip(script_models: ScriptModels, context: Context) -> None:
    main, executor = script_models(
        main=[
            plan_reply("Compute 17 * 23 with the calculator"),
            plan_reply(),  # replan after the step: nothing left
            AIMessage("17 * 23 is 391."),
        ],
        executor=[
            tool_call_reply("calculator", {"expression": "17 * 23"}),
            AIMessage("17 * 23 = 391"),
        ],
    )
    app = compile_for_test()

    result = await app.ainvoke(
        {"messages": [HumanMessage("What is 17 * 23?")]}, thread("t1"), context=context
    )

    assert result["messages"][-1].text == "17 * 23 is 391."
    # The executor really ran the calculator tool and saw its output.
    tool_outputs = [m.text for m in executor.calls[-1] if isinstance(m, ToolMessage)]
    assert tool_outputs == ["391"]
    # The executor got a focused task, not the transcript, and the server's own usage guidance.
    assert "Your step: Compute 17 * 23 with the calculator" in executor.calls[0][-1].text
    assert "- tools: Use calculator for all arithmetic." in executor.calls[0][0].text
    # The responder's system prompt carried the step result.
    assert "Result: 17 * 23 = 391" in main.calls[-1][0].text
    # The per-turn scratchpad was cleared for the next turn.
    snapshot = await app.aget_state(thread("t1"))
    assert snapshot.values["past_steps"] == []
    assert snapshot.values["plan"] == []


async def test_answers_directly_when_no_steps_are_needed(script_models: ScriptModels) -> None:
    _, executor = script_models(main=[plan_reply(), AIMessage("Paris.")])

    # Context given as a dict, the way Agent Server passes it; LangGraph coerces it to Context.
    result = await compile_for_test().ainvoke(
        {"messages": [HumanMessage("What's the capital of France?")]},
        thread("t2"),
        context={"model": MAIN_MODEL, "executor_model": EXECUTOR_MODEL},
    )

    assert result["messages"][-1].text == "Paris."
    assert executor.calls == []


async def test_step_budget_stops_a_planner_that_never_finishes(
    script_models: ScriptModels, context: Context
) -> None:
    # context.max_steps is 3: three plan/act rounds, then respond without asking the planner again.
    main, executor = script_models(
        main=[plan_reply("try again") for _ in range(3)] + [AIMessage("Partial answer.")],
        executor=[AIMessage(f"attempt {n}") for n in range(1, 4)],
    )

    result = await compile_for_test().ainvoke(
        {"messages": [HumanMessage("Loop forever")]}, thread("t3"), context=context
    )

    assert result["messages"][-1].text == "Partial answer."
    assert len(executor.calls) == 3
    assert len(main.calls) == 4  # three plans, one reply
    assert "Result: attempt 3" in main.calls[-1][0].text


async def test_second_turn_starts_clean_but_keeps_the_conversation(
    script_models: ScriptModels, context: Context
) -> None:
    main, _ = script_models(
        main=[
            plan_reply("Compute 2 ** 10"),
            plan_reply(),
            AIMessage("1024."),
            plan_reply(),  # turn two: nothing to execute
            AIMessage("You asked about 2 ** 10."),
        ],
        executor=[
            tool_call_reply("calculator", {"expression": "2 ** 10"}),
            AIMessage("2 ** 10 = 1024"),
        ],
    )
    app = compile_for_test()
    await app.ainvoke(
        {"messages": [HumanMessage("What is 2 ** 10?")]}, thread("t4"), context=context
    )

    result = await app.ainvoke(
        {"messages": [HumanMessage("What did I just ask?")]}, thread("t4"), context=context
    )

    assert result["messages"][-1].text == "You asked about 2 ** 10."
    turn_two_planner_call = main.calls[3]
    assert "(none yet)" in turn_two_planner_call[0].text  # no stale step results
    assert [m.text for m in turn_two_planner_call[1:]] == [
        "What is 2 ** 10?",
        "1024.",
        "What did I just ask?",
    ]


async def test_responder_sees_the_users_long_term_memories(
    script_models: ScriptModels, context: Context
) -> None:
    main, _ = script_models(main=[plan_reply(), AIMessage("About 8,849 metres.")])
    store = InMemoryStore()
    await remember(store, context.user_id, "Prefers metric units")
    await remember(store, "someone-else", "Prefers imperial units")

    await compile_for_test(store).ainvoke(
        {"messages": [HumanMessage("How tall is Everest?")]}, thread("t5"), context=context
    )

    responder_prompt = main.calls[-1][0].text
    assert "Prefers metric units" in responder_prompt
    assert "imperial" not in responder_prompt


async def test_still_answers_when_its_mcp_server_is_down(
    script_models: ScriptModels, context: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp, "connect", lambda _server: Client("http://127.0.0.1:9/mcp"))
    main, executor = script_models(main=[plan_reply(), AIMessage("I can't calculate that now.")])

    result = await compile_for_test().ainvoke(
        {"messages": [HumanMessage("What is 17 * 23?")]}, thread("t6"), context=context
    )

    assert result["messages"][-1].text == "I can't calculate that now."
    assert "Executor tools:\n(none available)" in main.calls[0][0].text
    assert executor.calls == []


def test_langgraph_json_points_at_a_compiled_graph_without_a_checkpointer() -> None:
    config = json.loads((ROOT / "langgraph.json").read_text())
    path, _, attribute = config["graphs"]["agent"].partition(":")
    spec = importlib.util.spec_from_file_location("langgraph_entrypoint", ROOT / path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    exported = getattr(module, attribute)
    assert isinstance(exported, CompiledStateGraph)
    assert exported.checkpointer is None  # Agent Server injects persistence
    assert set(graph.get_graph().nodes) == {"__start__", "plan", "act", "respond", "__end__"}
