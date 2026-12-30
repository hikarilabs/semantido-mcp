"""Evaluators score runs; unit tests assert behaviour. Add LLM-as-judge evaluators here as the
agent grows. LangSmith passes arguments by name (inputs, outputs, reference_outputs, ...)."""

from typing import Any


def includes_expected(outputs: dict[str, Any], reference_outputs: dict[str, Any]) -> dict[str, Any]:
    """Fraction of the expected substrings that appear in the answer (case-insensitive)."""
    answer = str(outputs.get("answer", "")).lower().replace(",", "")
    expected = [str(item).lower() for item in reference_outputs.get("must_include", [])]
    score = sum(item in answer for item in expected) / len(expected) if expected else 1.0
    return {"key": "includes_expected", "score": score}
