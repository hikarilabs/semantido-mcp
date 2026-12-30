"""The command line: check, defaults, and serving over stdio to a real MCP client."""

import getpass
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.client.transports import StdioTransport

from semantido_mcp import __version__, cli
from semantido_mcp.access.auth import hash_token, read_tokens_file
from semantido_mcp.cli import main
from semantido_mcp.settings import QUERY_SCOPE, READ_SCOPE, Settings
from tests.conftest import MODELS, REPO, TODAY
from tests.helpers import audit_records


@pytest.fixture(autouse=True)
def empty_working_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run from an empty directory, so a developer's .env can't change the results."""
    monkeypatch.chdir(tmp_path)


def test_check_passes_for_a_clean_layer_and_a_matching_database(
    demo_db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["check", "--models", MODELS, "--database-url", f"sqlite:///{demo_db}"]) == 0
    out = capsys.readouterr().out
    assert f"{MODELS}: 4 tables, 0 lint error(s), 0 warning(s)" in out
    assert "matches the layer" in out


def test_check_fails_when_the_database_has_drifted(
    demo_db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    drifted = tmp_path / "drifted.db"
    shutil.copy(demo_db, drifted)
    with sqlite3.connect(drifted) as connection:
        connection.execute("ALTER TABLE trades RENAME COLUMN status TO lifecycle_status")

    assert main(["check", "--models", MODELS, "--database-url", f"sqlite:///{drifted}"]) == 1
    out = capsys.readouterr().out
    assert "1 problem(s)" in out
    assert "column trades.status is missing from the database" in out


def test_says_what_to_set_when_there_is_no_layer(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check"]) == 1
    assert "Set SEMANTIDO_MCP_MODELS (or --models)" in capsys.readouterr().err


def test_bad_settings_exit_with_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--models", MODELS, "--business-timezone", "Mars/Olympus_Mons"]) == 2
    assert "unknown timezone 'Mars/Olympus_Mons'" in capsys.readouterr().err


def test_serve_is_the_default_command_and_flags_win(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SEMANTIDO_MCP_PORT", "8200")
    monkeypatch.setenv("SEMANTIDO_MCP_TRANSPORT", "http")
    seen: list[Settings] = []

    def fake_serve(settings: Settings) -> int:
        seen.append(settings)
        return 0

    monkeypatch.setattr(cli, "serve", fake_serve)
    assert main(["--models", MODELS, "--port", "9100", "--max-privacy-level", "restricted"]) == 0
    (settings,) = seen
    assert (settings.transport, settings.port) == ("http", 9100)  # env, then flag over env
    assert settings.max_privacy_level == "RESTRICTED"


def test_the_demo_script_builds_the_demo_database(tmp_path: Path) -> None:
    target = tmp_path / "demo" / "markets.db"
    result = subprocess.run(
        [sys.executable, "-m", "examples.markets.data", str(target)],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    )
    assert f"Wrote {target}" in result.stdout
    with sqlite3.connect(target) as connection:
        assert connection.execute("SELECT COUNT(*) FROM trades").fetchone() == (160,)


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit, match="0"):
        main(["--version"])
    assert capsys.readouterr().out.strip() == f"semantido-mcp {__version__}"


async def test_serves_over_stdio(demo_db: Path, tmp_path: Path) -> None:
    """The way Claude Desktop and Claude Code run it: a subprocess speaking MCP on stdio."""
    transport = StdioTransport(
        command=sys.executable,
        args=[
            "-m",
            "semantido_mcp",
            "--models",
            MODELS,
            "--app-dir",
            str(REPO),
            "--database-url",
            f"sqlite:///{demo_db}",
            "--today",
            TODAY.isoformat(),
            "--log-level",
            "WARNING",
        ],
        cwd=str(tmp_path),
    )
    async with Client(transport) as client:
        tools = {tool.name for tool in await client.list_tools()}
        result = await client.call_tool("run_query", {"sql": "SELECT COUNT(*) AS n FROM trades"})
        layer = await client.read_resource("semantido://layer")

    assert {"run_query", "check_query", "describe_table"} <= tools
    assert result.structured_content["rows"] == [[153]]
    assert "## Database Entities (4 tables)" in layer[0].text


async def test_stdio_ignores_token_settings_and_audits_the_local_user(
    demo_db: Path, tmp_path: Path
) -> None:
    """A token left in the environment mustn't hide the tools from a desktop client."""
    audit = tmp_path / "audit.jsonl"
    transport = StdioTransport(
        command=sys.executable,
        args=["-m", "semantido_mcp", "--models", MODELS, "--log-level", "WARNING"],
        env={
            **os.environ,
            "SEMANTIDO_MCP_APP_DIR": str(REPO),
            "SEMANTIDO_MCP_TOKEN": "left-over-token",
            "SEMANTIDO_MCP_DATABASE_URL": f"sqlite:///{demo_db}",
            "SEMANTIDO_MCP_AUDIT_LOG": str(audit),
        },
        cwd=str(tmp_path),
    )
    async with Client(transport) as client:
        tools = {tool.name for tool in await client.list_tools()}
        await client.call_tool("list_tables", {})

    assert "run_query" in tools
    (record,) = audit_records(audit)
    assert (record["name"], record["caller"]) == ("list_tables", f"local:{getpass.getuser()}")


def test_new_token_adds_a_client_and_prints_the_token_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tokens = tmp_path / "tokens.json"
    assert main(["new-token", "my-agent", "--tokens-file", str(tokens)]) == 0
    assert main(["new-token", "analyst", "--scope", READ_SCOPE, "--expires", "2027-06-30",
                 "--tokens-file", str(tokens)]) == 0  # fmt: skip
    lines = capsys.readouterr().out.splitlines()
    agent_token = lines[1]

    agent, analyst = read_tokens_file(tokens)
    assert (agent.client_id, agent.scopes) == ("my-agent", (READ_SCOPE, QUERY_SCOPE))
    assert agent.token_sha256 == hash_token(agent_token)
    assert agent_token not in tokens.read_text()  # only its hash is stored
    assert (analyst.scopes, analyst.expires.date().isoformat()) == ((READ_SCOPE,), "2027-06-30")


def test_new_token_wont_replace_a_client_silently(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tokens = tmp_path / "tokens.json"
    assert main(["new-token", "my-agent", "--tokens-file", str(tokens)]) == 0
    assert main(["new-token", "my-agent", "--tokens-file", str(tokens)]) == 1
    assert "my-agent already has a token" in capsys.readouterr().err


def test_new_token_without_a_file_prints_the_entry(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["new-token", "ci-runner", "--scope", READ_SCOPE]) == 0
    out = capsys.readouterr().out.splitlines()
    entry = json.loads(out[-1])
    assert (entry["client_id"], entry["scopes"]) == ("ci-runner", [READ_SCOPE])
    assert entry["token_sha256"] == hash_token(out[1])


def test_check_validates_the_tokens_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tokens = tmp_path / "tokens.json"
    main(["new-token", "my-agent", "--tokens-file", str(tokens)])
    monkeypatch.setenv("SEMANTIDO_MCP_TOKENS_FILE", str(tokens))
    assert main(["check", "--models", MODELS]) == 0
    assert f"{tokens}: 1 client(s)" in capsys.readouterr().out

    tokens.write_text("{not json")
    assert main(["check", "--models", MODELS]) == 1
    assert "isn't valid JSON" in capsys.readouterr().err
