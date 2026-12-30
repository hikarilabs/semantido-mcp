"""Composition root: wires nodes and edges and nothing else. `langgraph.json` points at `graph`.

START -> plan -> act -> plan -> ... (while the planner returns steps)
         plan -> respond -> END     (once it returns none, or the step budget is spent)
"""

from langgraph.graph import END, START, StateGraph

from semantic_agent.context import Context
from semantic_agent.nodes import act, plan, respond
from semantic_agent.routing import after_plan
from semantic_agent.state import InputState, OutputState, State


def build_graph() -> StateGraph[State, Context, InputState, OutputState]:
    """The uncompiled graph, so tests and scripts can attach their own checkpointer and store."""
    builder = StateGraph(
        State, context_schema=Context, input_schema=InputState, output_schema=OutputState
    )
    builder.add_node("plan", plan)
    builder.add_node("act", act)
    builder.add_node("respond", respond)
    builder.add_edge(START, "plan")
    builder.add_conditional_edges("plan", after_plan, ["act", "respond"])
    builder.add_edge("act", "plan")
    builder.add_edge("respond", END)
    return builder


# No checkpointer or store here: Agent Server and `langgraph dev` supply both.
graph = build_graph().compile(name="agent")
