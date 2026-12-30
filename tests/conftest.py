import os
from datetime import date
from pathlib import Path

import pytest
from fastmcp import FastMCP
from semantido import SemanticLayer

from examples.markets import build_layer
from examples.markets.data import build
from semantido_mcp.layer.catalog import Catalog
from semantido_mcp.server import build_server
from semantido_mcp.settings import Settings
from semantido_mcp.sql.guard import SqlGuard

MODELS = "examples.markets"
REPO = Path(__file__).resolve().parent.parent  # what puts MODELS on a subprocess's import path
TABLES = {"counterparties", "fx_rates", "trade_legs", "trades"}
# The demo data runs from 2026-11-02 to 2026-12-16; "today" is frozen the day after.
TODAY = date(2026, 12, 17)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a developer's SEMANTIDO_MCP_* variables out of the tests."""
    for name in list(os.environ):
        if name.startswith("SEMANTIDO_MCP_"):
            monkeypatch.delenv(name)


@pytest.fixture(scope="session")
def demo_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build(tmp_path_factory.mktemp("data") / "markets.db")


@pytest.fixture(scope="session")
def layer() -> SemanticLayer:
    return build_layer()


@pytest.fixture
def settings(demo_db: Path) -> Settings:
    """The demo layer on the demo database: queries run."""
    return Settings(
        _env_file=None,
        models=MODELS,
        database_url=f"sqlite:///{demo_db}",
        query_timeout_seconds=1,
        today=TODAY,
    )


@pytest.fixture
def server(settings: Settings) -> FastMCP:
    """The real server on the demo database, without auth, for in-memory clients."""
    return build_server(settings)


@pytest.fixture
def context_settings() -> Settings:
    """The demo layer with no database: context and checks only."""
    return Settings(_env_file=None, models=MODELS, dialect="sqlite", today=TODAY)


@pytest.fixture
def context_server(context_settings: Settings) -> FastMCP:
    return build_server(context_settings)


@pytest.fixture(scope="session")
def catalog(layer: SemanticLayer) -> Catalog:
    return Catalog(layer, dialect="sqlite")


@pytest.fixture(scope="session")
def guard(catalog: Catalog) -> SqlGuard:
    return SqlGuard(catalog)
