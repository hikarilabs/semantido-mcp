"""Loads the semantic layer named by SEMANTIDO_MCP_MODELS: `module` or `module:attribute`.

The attribute (`build_layer` when left out) can be:

- a function that takes no arguments and returns a SemanticLayer; use this when the layer has a
  concept registry: `return Base.sync_semantic_layer(concept_registry=REGISTRY)`
- a SemanticLayer
- a semantido declarative base, whose models are synced into a layer (without concepts)
"""

import importlib
import sys
from pathlib import Path
from typing import Any

from semantido import SemanticLayer

from semantido_mcp.errors import LayerLoadError

DEFAULT_ATTRIBUTE = "build_layer"


def load_layer(target: str, *, app_dir: str | Path = ".") -> SemanticLayer:
    module_name, _, attribute = (part.strip() for part in target.partition(":"))
    if not module_name:
        raise LayerLoadError(f"{target!r} names no module; use module or module:attribute")

    directory = str(Path(app_dir).resolve())
    if directory not in sys.path:
        sys.path.insert(0, directory)
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        if exc.name and (exc.name == module_name or module_name.startswith(f"{exc.name}.")):
            raise LayerLoadError(
                f"can't import {module_name!r}: it isn't installed and isn't under {directory}. "
                "Run the server in your project's environment, or point --app-dir at the "
                "directory that contains it."
            ) from exc
        raise  # something the models module itself imports is missing: show the real error

    name = attribute or DEFAULT_ATTRIBUTE
    if not hasattr(module, name):
        hint = "" if attribute else "; name the object to load with module:attribute"
        raise LayerLoadError(f"{module_name} has no {name!r}{hint}")
    label = f"{module_name}:{name}"
    layer = _as_layer(getattr(module, name), label)
    if not layer.tables:
        raise LayerLoadError(f"{label} gave a semantic layer with no tables")
    return layer


def _as_layer(obj: Any, label: str) -> SemanticLayer:
    if isinstance(obj, SemanticLayer):
        return obj
    if isinstance(obj, type) and hasattr(obj, "sync_semantic_layer"):
        return obj.sync_semantic_layer()
    if callable(obj):
        result = obj()
        if isinstance(result, SemanticLayer):
            return result
        raise LayerLoadError(f"{label}() returned {type(result).__name__}, not a SemanticLayer")
    raise LayerLoadError(
        f"{label} is a {type(obj).__name__}; expected a function that returns a SemanticLayer, "
        "a SemanticLayer, or a semantido declarative base"
    )
