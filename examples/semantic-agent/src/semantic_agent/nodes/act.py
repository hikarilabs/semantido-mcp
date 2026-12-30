"""Executor step: runs the next plan step through the create_agent tool loop."""

from typing import Any

from langchain_core.messages import HumanMessage
from langgraph.runtime import Runtime

from semantic_agent import prompts
from semantic_agent.agents import build_executor
from semantic_agent.context import Context, get_context
from semantic_agent.state import State, StepResult


async def act(state: State, runtime: Runtime[Context]) -> dict[str, Any]:
    ctx = get_context(runtime)
    step = state.plan[0]
    task = prompts.render(
        "executor_task",
        question=state.question,
        past_steps=prompts.format_steps(state.past_steps),
        step=step,
    )
    executor = await build_executor(ctx.executor_model)
    # The executor gets one focused task rather than the whole transcript, and its tool-call
    # chatter stays out of the parent's messages: only the step's outcome comes back.
    result = await executor.ainvoke({"messages": [HumanMessage(task)]}, context=ctx)
    outcome = result["messages"][-1].text or "(no output)"
    return {"past_steps": [StepResult(step=step, result=outcome)]}
