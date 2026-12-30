from semantic_agent.routing import after_plan
from semantic_agent.state import State


def test_acts_while_steps_remain() -> None:
    assert after_plan(State(plan=["look something up"])) == "act"


def test_responds_once_the_plan_is_empty() -> None:
    assert after_plan(State()) == "respond"
