from langchain_core.messages import AIMessage

from evals.evaluators import includes_expected
from evals.run_evals import load_examples, run_local
from semantic_agent.context import Context
from tests.conftest import ScriptModels
from tests.fakes import plan_reply, tool_call_reply


def test_scores_the_fraction_of_expected_text_found() -> None:
    reference = {"must_include": ["391", "seventeen"]}
    assert includes_expected({"answer": "It's 391."}, reference)["score"] == 0.5
    assert includes_expected({"answer": "1,000"}, {"must_include": ["1000"]})["score"] == 1.0
    assert includes_expected({"answer": "anything"}, {})["score"] == 1.0


def test_dataset_rows_have_a_question_and_expectations() -> None:
    examples = load_examples()
    assert examples
    for example in examples:
        assert example["inputs"]["question"]
        assert example["outputs"]["must_include"]


async def test_local_harness_runs_the_agent_and_scores_it(
    script_models: ScriptModels, context: Context
) -> None:
    script_models(
        main=[plan_reply("Compute 17 * 23"), plan_reply(), AIMessage("It's 391.")],
        executor=[
            tool_call_reply("calculator", {"expression": "17 * 23"}),
            AIMessage("17 * 23 = 391"),
        ],
    )

    rows = await run_local(load_examples()[:1], context=context)

    assert rows == [
        {"question": "What is 17 * 23?", "answer": "It's 391.", "includes_expected": 1.0}
    ]
