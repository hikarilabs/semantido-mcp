"""Run the eval dataset against the agent.

    uv run python -m evals.run_evals          # sync dataset to LangSmith, run an experiment
    uv run python -m evals.run_evals --local  # score locally and print a table

Both modes call the models in Context(), so provider keys must be set (in .env is fine).
"""

import argparse
import asyncio
import json
import os
import sys
from functools import partial
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from langchain_core.messages import HumanMessage

from evals.evaluators import includes_expected
from semantic_agent.context import Context
from semantic_agent.graph import graph

DATASET_PATH = Path(__file__).parent / "datasets" / "smoke.jsonl"
DATASET_NAME = "semantic-agent-smoke"
EVALUATORS = [includes_expected]


def load_examples(path: Path = DATASET_PATH) -> list[dict[str, Any]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


async def target(inputs: dict[str, Any], *, context: Context | None = None) -> dict[str, Any]:
    result = await graph.ainvoke(
        {"messages": [HumanMessage(inputs["question"])]}, context=context or Context()
    )
    return {"answer": result["messages"][-1].text}


async def run_local(
    examples: list[dict[str, Any]], *, context: Context | None = None
) -> list[dict[str, Any]]:
    rows = []
    for example in examples:
        outputs = await target(example["inputs"], context=context)
        row: dict[str, Any] = {"question": example["inputs"]["question"], **outputs}
        for evaluator in EVALUATORS:
            result = evaluator(outputs, example["outputs"])
            row[result["key"]] = result["score"]
        rows.append(row)
    return rows


async def run_langsmith(examples: list[dict[str, Any]], *, context: Context | None = None) -> None:
    from langsmith import Client, aevaluate

    client = Client()
    if not client.has_dataset(dataset_name=DATASET_NAME):
        dataset = client.create_dataset(DATASET_NAME, description="Smoke tests for semantic-agent")
        client.create_examples(dataset_id=dataset.id, examples=examples)
    await aevaluate(
        partial(target, context=context),
        data=DATASET_NAME,
        evaluators=EVALUATORS,
        experiment_prefix="semantic-agent",
        max_concurrency=2,
        client=client,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--local", action="store_true", help="score locally, skip LangSmith")
    args = parser.parse_args()
    load_dotenv()
    examples = load_examples()

    if args.local:
        rows = asyncio.run(run_local(examples))
        for row in rows:
            print(f"{row['includes_expected']:.2f}  {row['question']}\n      -> {row['answer']}")
        mean = sum(row["includes_expected"] for row in rows) / len(rows)
        print(f"\nmean includes_expected: {mean:.2f} over {len(rows)} examples")
        return

    if not os.getenv("LANGSMITH_API_KEY"):
        sys.exit("Set LANGSMITH_API_KEY (or run with --local).")
    asyncio.run(run_langsmith(examples))


if __name__ == "__main__":
    main()
