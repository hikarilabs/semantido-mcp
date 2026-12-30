"""The lightning lesson's before-and-after: the same questions without and with the semantic layer.

    uv run python -m evals.before_after                      # every question, 5 runs per setup
    uv run python -m evals.before_after --question month_on_month --runs 10

- before: the agent gets the "warehouse" server (evals/warehouse_server.py), which hands it the
  database's table definitions and runs its SQL unchecked.
- after: it gets semantido-mcp over the same database.

The local tools and any other servers in MCP_SERVERS are in both, so the semantic layer is the
only difference. Each answer is scored against the figures in datasets/before_after.jsonl, and
every run is saved to evals/results/ with the tools it called, to help pick the one to show.

Start both servers on the same database first: `make demo` in semantido-mcp, `make warehouse`
here. The models in Context() are called, so provider keys must be set (.env is fine).
"""

import argparse
import asyncio
import json
import logging
import os
import re
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO
from uuid import UUID

from dotenv import load_dotenv
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.messages import HumanMessage

from semantic_agent.context import Context
from semantic_agent.graph import graph
from semantic_agent.settings import MCPServer, get_settings
from semantic_agent.tools import get_tools, mcp

DATASET_PATH = Path(__file__).parent / "datasets" / "before_after.jsonl"
RESULTS_DIR = Path(__file__).parent / "results"
WAREHOUSE_URL = "http://127.0.0.1:8200/mcp"
SETUPS = {"before": "Before: raw schema", "after": "After: semantido-mcp"}
VERDICTS = ("right", "near", "wrong", "unclear", "error")


def load_examples(path: Path = DATASET_PATH) -> list[dict[str, Any]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


# --- scoring -----------------------------------------------------------------------------------

_NUMBER = re.compile(
    r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?"
    r"(?:\s*(%|percent\b|per cent\b|bn\b|billion\b|b\b|mn\b|million\b|m\b|k\b|thousand\b))?",
    re.IGNORECASE,
)
_SCALE = {"bn": 1e9, "billion": 1e9, "b": 1e9, "mn": 1e6, "million": 1e6, "m": 1e6}
_SCALE |= {"k": 1e3, "thousand": 1e3}
_PERCENT = {"%", "percent", "per cent"}


def numbers(text: str) -> list[tuple[float, float, bool]]:
    """Each number in the text as (value, half a unit in its last digit, is it a percentage).

    "1.94bn" is (1.94e9, 0.005e9, False): a figure matches anything that rounds to it, so
    "-47%" matches -47.18 and "9.0%" matches 8.97, but "9.2%" doesn't match 9.31. Signs are
    dropped, since answers say "down 9%" as often as "-9%".
    """
    found = []
    for match in _NUMBER.finditer(text):
        whole, decimals, unit = match.group(1), match.group(2) or "", (match.group(3) or "").lower()
        scale = 1.0 if unit in _PERCENT else _SCALE.get(unit, 1.0)
        places = max(len(decimals) - 1, 0)
        value = float(whole.replace(",", "") + decimals) * scale
        found.append((value, 0.5 * 10**-places * scale, unit in _PERCENT))
    return found


def score(answer: str, example: dict[str, Any]) -> tuple[str, str]:
    """(verdict, why) for one answer: right beats near beats wrong; unclear if no figure fits."""
    percent = example["unit"] == "percent"
    found = [
        (value, slack) for value, slack, is_percent in numbers(answer) if is_percent == percent
    ]
    for verdict in ("right", "near", "wrong"):
        for known in example["answers"]:
            target = abs(known["value"])
            if known["verdict"] == verdict and any(
                abs(value - target) <= slack + 1e-9 * max(target, 1.0) for value, slack in found
            ):
                return verdict, known["why"]
    return "unclear", "none of the known figures; read the answer"


# --- the two setups ----------------------------------------------------------------------------


def server_configs(
    configured: dict[str, MCPServer], warehouse_url: str
) -> dict[str, dict[str, dict[str, str]]]:
    """MCP_SERVERS for each setup: the same other servers, plus warehouse or semantido."""
    if "semantido" not in configured:
        raise SystemExit('MCP_SERVERS has no "semantido" entry, which the after setup needs.')
    others = {
        name: _entry(server)
        for name, server in configured.items()
        if name not in {"semantido", "warehouse"}
    }
    return {
        "before": {**others, "warehouse": {"url": warehouse_url}},
        "after": {**others, "semantido": _entry(configured["semantido"])},
    }


def _entry(server: MCPServer) -> dict[str, str]:
    entry = {"url": server.url}
    if server.token is not None:
        entry["token"] = server.token.get_secret_value()
    return entry


def use_servers(servers: dict[str, dict[str, str]]) -> None:
    os.environ["MCP_SERVERS"] = json.dumps(servers)
    get_settings.cache_clear()
    mcp.clear_cache()


async def check_setup(setup: str) -> None:
    """Stop before any run if the setup's data server is missing: runs without it prove nothing."""
    names = [tool.name for tool in await get_tools()]
    if not any(name.endswith("run_query") for name in names):
        start = "make warehouse" if setup == "before" else "make demo, in semantido-mcp"
        raise SystemExit(
            f"The {setup} setup has no run_query tool. Start its server ({start}), and check any "
            "warning above about mcp.lock.json."
        )


# --- runs --------------------------------------------------------------------------------------


class ToolCalls(AsyncCallbackHandler):
    """Every tool call in a run, the executor's included, and how each one ended."""

    def __init__(self) -> None:
        self.calls: dict[UUID, dict[str, Any]] = {}

    async def on_tool_start(
        self,
        serialized: dict[str, Any],
        input_str: str,
        *,
        run_id: UUID,
        inputs: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        name = (serialized or {}).get("name") or kwargs.get("name")
        self.calls[run_id] = {"tool": name, "input": inputs if inputs is not None else input_str}

    async def on_tool_end(self, output: Any, *, run_id: UUID, **kwargs: Any) -> None:
        if run_id in self.calls:
            self.calls[run_id]["output"] = _preview(getattr(output, "content", output))

    async def on_tool_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        if run_id in self.calls:
            self.calls[run_id]["error"] = _preview(error)


def _preview(value: Any, limit: int = 600) -> str:
    text = value if isinstance(value, str) else str(value)
    return text if len(text) <= limit else f"{text[:limit]}..."


async def ask(question: str, context: Context) -> dict[str, Any]:
    """One run of the agent: its answer, the tools it called, and how long it took."""
    calls = ToolCalls()
    started = time.monotonic()
    try:
        result = await graph.ainvoke(
            {"messages": [HumanMessage(question)]}, {"callbacks": [calls]}, context=context
        )
        answer, error = result["messages"][-1].text, None
    except Exception as exc:  # a failed run is a result too
        answer, error = "", f"{type(exc).__name__}: {exc}"
    return {
        "answer": answer,
        "error": error,
        "tools": list(calls.calls.values()),
        "seconds": round(time.monotonic() - started, 1),
    }


async def compare(
    examples: list[dict[str, Any]],
    *,
    setups: list[str],
    runs: int,
    context: Context,
    warehouse_url: str,
    out: TextIO,
) -> list[dict[str, Any]]:
    """Ask every question `runs` times in each setup; write each run to `out` as it finishes."""
    configs = server_configs(get_settings().mcp_servers, warehouse_url)
    previous = os.environ.get("MCP_SERVERS")
    records: list[dict[str, Any]] = []
    try:
        for setup in setups:
            use_servers(configs[setup])
            await check_setup(setup)
            for example in examples:
                for run in range(1, runs + 1):
                    outcome = await ask(example["question"], context)
                    error = outcome["error"]
                    verdict, why = ("error", error) if error else score(outcome["answer"], example)
                    record = {
                        "setup": setup,
                        "question": example["id"],
                        "run": run,
                        "verdict": verdict,
                        "why": why,
                        **outcome,
                    }
                    records.append(record)
                    out.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
                    out.flush()
                    print(
                        f"{setup:<7} {example['id']:<15} run {run}/{runs}  {verdict:<8} {why}"
                        f"  ({outcome['seconds']} s)",
                        flush=True,
                    )
    finally:
        if previous is None:
            os.environ.pop("MCP_SERVERS", None)
        else:
            os.environ["MCP_SERVERS"] = previous
        get_settings.cache_clear()
        mcp.clear_cache()
    return records


def report(examples: list[dict[str, Any]], records: list[dict[str, Any]], setups: list[str]) -> str:
    """A Markdown table of what each setup got, question by question."""
    lines = [
        "| Question | " + " | ".join(SETUPS[setup] for setup in setups) + " |",
        "|---" * (len(setups) + 1) + "|",
    ]
    for example in examples:
        cells = []
        for setup in setups:
            mine = [r for r in records if r["setup"] == setup and r["question"] == example["id"]]
            counts = Counter(r["verdict"] for r in mine)
            cell = ", ".join(f"{counts[v]} {v}" for v in VERDICTS if counts[v]) or "not run"
            misses = Counter(r["why"] for r in mine if r["verdict"] in {"near", "wrong"})
            if misses:
                cell += f" (most often: {misses.most_common(1)[0][0]})"
            cells.append(cell)
        lines.append(f"| {example['label']} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    examples = load_examples()
    parser = argparse.ArgumentParser(description="Compare answers without and with the layer.")
    parser.add_argument("--runs", type=int, default=5, help="runs per question and setup")
    parser.add_argument(
        "--question",
        action="append",
        choices=[example["id"] for example in examples],
        help="only this question (repeatable)",
    )
    parser.add_argument("--setup", action="append", choices=list(SETUPS), help="only this setup")
    parser.add_argument("--model", help="planner and responder, e.g. anthropic:claude-sonnet-5-5")
    parser.add_argument("--executor-model", help="the model that calls the tools")
    parser.add_argument("--warehouse-url", default=WAREHOUSE_URL)
    args = parser.parse_args(argv)
    load_dotenv()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    chosen = [
        example for example in examples if not args.question or example["id"] in args.question
    ]
    setups = [setup for setup in SETUPS if not args.setup or setup in args.setup]
    models = {"model": args.model, "executor_model": args.executor_model}
    context = Context(
        user_id="before-after", **{key: value for key, value in models.items() if value}
    )
    RESULTS_DIR.mkdir(exist_ok=True)
    path = RESULTS_DIR / f"before-after-{datetime.now():%Y%m%d-%H%M%S}.jsonl"
    with path.open("w", encoding="utf-8") as out:
        records = asyncio.run(
            compare(
                chosen,
                setups=setups,
                runs=args.runs,
                context=context,
                warehouse_url=args.warehouse_url,
                out=out,
            )
        )
    print(f"\n{report(chosen, records, setups)}\n\nEvery run, with the tools it called: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
