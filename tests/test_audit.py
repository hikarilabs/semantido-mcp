"""The audit log: one record per call, read and prompt, with the decision and never the data."""

import getpass
from pathlib import Path

import pytest
from fastmcp import Client, FastMCP

from semantido_mcp import __version__
from semantido_mcp.access import audit
from semantido_mcp.server import build_server
from semantido_mcp.settings import Settings
from tests.helpers import audit_records, call, log_text, read
from tests.test_tools import FAN_OUT


@pytest.fixture
def log_path(tmp_path: Path) -> Path:
    return tmp_path / "logs" / "audit.jsonl"  # the directory is created for you


@pytest.fixture
def audited(settings: Settings, log_path: Path) -> FastMCP:
    return build_server(settings.model_copy(update={"audit_log": str(log_path)}))


async def test_records_every_call_with_its_decision(audited: FastMCP, log_path: Path) -> None:
    await call(audited, "describe_table", table="trades")
    await call(audited, "run_query", sql="SELECT COUNT(*) FROM trades")
    await call(audited, "run_query", sql=FAN_OUT)
    await call(audited, "run_query", sql="SELECT no_such_column FROM trades")
    await call(audited, "check_query", sql=FAN_OUT)
    await read(audited, "semantido://tables/trades")
    async with Client(audited) as client:
        await client.get_prompt("answer_data_question", {"question": "How many trades?"})

    records = audit_records(log_path)
    assert [(r["event"], r["name"], r["outcome"]) for r in records] == [
        ("tool", "describe_table", "ok"),
        ("tool", "run_query", "ok"),
        ("tool", "run_query", "refused"),
        ("tool", "run_query", "error"),
        ("tool", "check_query", "refused"),
        ("resource", "semantido://tables/trades", "ok"),
        ("prompt", "answer_data_question", "ok"),
    ]
    ran, refused, failed = records[1], records[2], records[3]
    assert ran["arguments"] == {"sql": "SELECT COUNT(*) FROM trades"}
    assert ran["sql"].endswith("LIMIT 101")  # what actually ran, after the guard
    assert ran["applied_filters"] == {"trades": ["status <> 'CANCELLED'"]}
    assert (ran["rows"], ran["truncated"]) == (1, False)
    assert "adds up trades values after joining trade_legs" in refused["reason"]
    assert "sql" not in refused  # nothing ran
    assert "no such column" in failed["reason"]
    assert records[4]["reason"] == refused["reason"]
    for record in records:
        assert record["caller"] == f"local:{getpass.getuser()}"
        assert (record["layer"], record["version"]) == ("markets", __version__)
        assert record["ts"].endswith("Z")
        assert record["duration_ms"] >= 0


async def test_never_holds_result_rows(audited: FastMCP, log_path: Path) -> None:
    result = await call(audited, "run_query", sql="SELECT legal_name FROM counterparties")
    assert ["Northwind Bank plc"] in result.structured_content["rows"]
    (record,) = audit_records(log_path)
    assert record["rows"] == 8
    assert "Northwind" not in log_text(log_path)


async def test_trims_very_long_arguments(audited: FastMCP, log_path: Path) -> None:
    sql = "SELECT 1 /* " + "x" * 20_000 + " */"
    await call(audited, "check_query", sql=sql)
    (record,) = audit_records(log_path)
    assert record["arguments"]["sql"].endswith("... [10015 more]")  # 20,015 characters, 10,000 kept


async def test_can_write_to_stderr(settings: Settings, capsys: pytest.CaptureFixture[str]) -> None:
    server = build_server(settings.model_copy(update={"audit_log": "-"}))
    await call(server, "list_tables")
    captured = capsys.readouterr()
    assert '"name":"list_tables","outcome":"ok"' in captured.err
    assert captured.out == ""


def test_notes_outside_a_call_are_ignored() -> None:
    audit.note(rows=3)  # no record in progress: nothing to do, nothing raised
