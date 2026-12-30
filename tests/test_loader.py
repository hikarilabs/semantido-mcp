"""Loading the layer from SEMANTIDO_MCP_MODELS: `module` or `module:attribute`."""

import sys
import textwrap
import uuid
from collections.abc import Callable
from pathlib import Path

import pytest

from semantido_mcp.errors import LayerLoadError
from semantido_mcp.layer.loader import load_layer
from tests.conftest import MODELS, TABLES

BOOKS = textwrap.dedent(
    """
    from semantido import SemanticBase, semantic_table
    from sqlalchemy import Column, Integer, String
    from sqlalchemy.orm import DeclarativeBase


    class Base(SemanticBase, DeclarativeBase):
        pass


    @semantic_table(description="Books on the shelf; one row per book.")
    class Book(Base):
        __tablename__ = "books"

        book_id = Column(Integer, primary_key=True)
        title = Column(String(200))
    """
)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[str], str]:
    """Writes a module into a project directory and returns its (unique) name."""
    monkeypatch.setattr(sys, "path", list(sys.path))  # undo the loader's sys.path change

    def write(source: str) -> str:
        name = f"layer_{uuid.uuid4().hex}"
        (tmp_path / f"{name}.py").write_text(source)
        return name

    return write


def test_a_module_alone_uses_its_build_layer() -> None:
    layer = load_layer(MODELS)
    assert set(layer.tables) == TABLES
    assert layer.concept_registry is not None


def test_a_function_by_name() -> None:
    assert set(load_layer(f"{MODELS}:build_layer").tables) == TABLES


def test_a_declarative_base_is_synced_without_concepts() -> None:
    layer = load_layer(f"{MODELS}.model:Base")
    assert set(layer.tables) == TABLES
    assert layer.concept_registry is None


def test_app_dir_puts_your_project_on_the_import_path(
    project: Callable[[str], str], tmp_path: Path
) -> None:
    name = project(BOOKS + "\n\ndef build_layer():\n    return Base.sync_semantic_layer()\n")
    assert set(load_layer(name, app_dir=tmp_path).tables) == {"books"}


def test_a_ready_made_layer(project: Callable[[str], str], tmp_path: Path) -> None:
    name = project(BOOKS + "\n\nLAYER = Base.sync_semantic_layer()\n")
    assert set(load_layer(f"{name}:LAYER", app_dir=tmp_path).tables) == {"books"}


@pytest.mark.parametrize(
    ("target", "message"),
    [
        ("", "names no module"),
        (":build_layer", "names no module"),
        ("surely_not_a_module", "can't import 'surely_not_a_module'"),
        (f"{MODELS}:no_such_thing", "has no 'no_such_thing'$"),
        ("examples", "has no 'build_layer'; name the object to load"),
        (f"{MODELS}.concepts:REGISTRY", "is a ConceptRegistry; expected a function"),
    ],
)
def test_explains_targets_it_cannot_load(target: str, message: str) -> None:
    with pytest.raises(LayerLoadError, match=message):
        load_layer(target)


@pytest.mark.parametrize(
    ("source", "message"),
    [
        ("def build_layer():\n    return 42\n", r"build_layer\(\) returned int, not a Semantic"),
        (
            "from semantido import SemanticLayer\n\ndef build_layer():\n"
            "    return SemanticLayer()\n",
            "gave a semantic layer with no tables",
        ),
    ],
)
def test_explains_layers_it_cannot_use(
    project: Callable[[str], str], tmp_path: Path, source: str, message: str
) -> None:
    with pytest.raises(LayerLoadError, match=message):
        load_layer(project(source), app_dir=tmp_path)


def test_a_missing_dependency_of_your_models_shows_the_real_error(
    project: Callable[[str], str], tmp_path: Path
) -> None:
    name = project("import surely_missing_dependency_xyz\n")
    with pytest.raises(ModuleNotFoundError, match="surely_missing_dependency_xyz"):
        load_layer(name, app_dir=tmp_path)
