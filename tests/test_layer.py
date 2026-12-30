"""The demo layer itself, and the start-up checks that keep a broken layer away from agents."""

import shutil
import sqlite3
from pathlib import Path

import pytest
from semantido.exporters import to_json
from semantido.lint import Finding, Severity, lint_layer

from examples.markets import build_layer
from semantido_mcp import server as server_module
from semantido_mcp.errors import StartupError
from semantido_mcp.layer.catalog import Catalog
from semantido_mcp.server import build_server
from semantido_mcp.settings import Settings
from semantido_mcp.sql.database import create_readonly_engine, schema_drift
from tests.conftest import MODELS


def test_layer_lints_clean_and_exports_deterministically() -> None:
    layer = build_layer()
    assert lint_layer(layer) == []
    assert to_json(layer) == to_json(build_layer())


def test_layer_captures_the_join_without_a_foreign_key() -> None:
    relationships = {
        (rel["from_table"], rel["to_table"]): rel
        for rel in build_layer().to_dict()["relationships"]
    }
    fx = relationships[("trades", "fx_rates")]
    assert fx["relationship_type"] == "many-to-one"
    assert fx["join_condition"] == (
        "trades.currency = fx_rates.currency AND trades.trade_date = fx_rates.rate_date"
    )
    assert relationships[("trades", "trade_legs")]["relationship_type"] == "one-to-many"


def test_demo_database_matches_the_layer(demo_db: Path, catalog: Catalog) -> None:
    engine = create_readonly_engine(f"sqlite:///{demo_db}")
    assert schema_drift(engine, catalog.physical_columns()) == []


def drifted_copy(demo_db: Path, target: Path, statement: str) -> Path:
    shutil.copy(demo_db, target)
    with sqlite3.connect(target) as connection:
        connection.execute(statement)
    return target


@pytest.mark.parametrize(
    ("statement", "problem"),
    [
        (
            "ALTER TABLE trades RENAME COLUMN status TO lifecycle_status",
            r"column trades\.status is missing",
        ),
        ("DROP TABLE trade_legs", "table 'trade_legs' is missing"),
    ],
)
def test_refuses_to_start_when_the_database_has_drifted(
    demo_db: Path, tmp_path: Path, statement: str, problem: str
) -> None:
    drifted = drifted_copy(demo_db, tmp_path / "drifted.db", statement)
    settings = Settings(_env_file=None, models=MODELS, database_url=f"sqlite:///{drifted}")
    with pytest.raises(StartupError, match=problem):
        build_server(settings)


def test_refuses_to_serve_a_layer_that_fails_lint(
    context_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    error = Finding("SL009", Severity.ERROR, "trades", "joins concepts that are DISTINCT_FROM")
    monkeypatch.setattr(server_module, "lint_layer", lambda layer: [error])
    with pytest.raises(StartupError, match=r"failed lint:\nSL009 error\s+trades: joins"):
        build_server(context_settings)


def test_database_is_read_only_even_without_the_guard(demo_db: Path) -> None:
    engine = create_readonly_engine(f"sqlite:///{demo_db}")
    with engine.connect() as connection, pytest.raises(Exception, match=r"readonly|read-only"):
        connection.exec_driver_sql("DELETE FROM trades")


def test_missing_database_explains_how_to_build_it(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match=r"python -m examples\.markets\.data"):
        create_readonly_engine(f"sqlite:///{tmp_path / 'nope.db'}")
