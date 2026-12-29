"""Markets demo: counterparties, trades, swap legs and FX rates, with the traps agents fall into.

    uv run python -m examples.markets.data data/markets.db
    uv run semantido-mcp --models examples.markets --database-url sqlite:///data/markets.db

Your own layer looks the same: annotated models, a concept registry, and a `build_layer()`.
"""

from semantido import SemanticLayer

from examples.markets.concepts import REGISTRY
from examples.markets.model import Base


def build_layer() -> SemanticLayer:
    """Extract the semantic layer from the models (deterministic for the same models)."""
    return Base.sync_semantic_layer(concept_registry=REGISTRY)


__all__ = ["REGISTRY", "Base", "build_layer"]
