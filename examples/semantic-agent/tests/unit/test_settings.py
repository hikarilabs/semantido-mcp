"""Settings: which source wins."""

from pathlib import Path

import pytest

from semantic_agent.settings import Settings


def test_mcp_servers_in_the_environment_replace_those_in_dotenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """evals/before_after.py relies on it: its "before" agent must not get the semantic layer."""
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        'MCP_SERVERS={"semantido": {"url": "http://semantido.test/mcp"}}\nLOG_LEVEL=DEBUG\n'
    )
    monkeypatch.setenv("MCP_SERVERS", '{"warehouse": {"url": "http://warehouse.test/mcp"}}')
    settings = Settings(_env_file=dotenv)
    assert list(settings.mcp_servers) == ["warehouse"]
    assert settings.log_level == "DEBUG"  # the rest of .env still counts

    monkeypatch.delenv("MCP_SERVERS")
    assert list(Settings(_env_file=dotenv).mcp_servers) == ["semantido"]
