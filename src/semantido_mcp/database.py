"""Read-only database access with a per-query time limit. Only used when a database is set.

SQLite files are opened with `mode=ro` and `PRAGMA query_only`, so writes fail in the database
itself even if a statement got past the SQL guard. SQLite has no statement timeout, so a
progress handler interrupts queries that run past their deadline. Other databases rely on a
read-only role and their own statement timeout, with the guard as the second line.
"""

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event, inspect
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError


class QueryTimeout(Exception):
    pass


@dataclass(frozen=True)
class Rows:
    columns: list[str]
    rows: list[list[Any]]


def create_readonly_engine(url: str) -> Engine:
    parsed = make_url(url)
    if parsed.get_backend_name() != "sqlite":
        # Point other databases at a role that can only SELECT; the guard is the second line.
        return create_engine(parsed)

    path = Path(parsed.database or "").resolve()
    if not path.is_file():
        raise FileNotFoundError(
            f"SQLite database not found at {path}. "
            f"To build the demo one there, in a clone: python -m examples.markets.data {path}"
        )
    engine = create_engine(
        f"sqlite+pysqlite:///file:{path}?mode=ro&uri=true",
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def _query_only(dbapi_connection: Any, _record: Any) -> None:
        dbapi_connection.execute("PRAGMA query_only = ON")

    return engine


def fetch(engine: Engine, sql: str, *, limit: int, timeout_seconds: float) -> Rows:
    """Run one statement and return up to `limit` rows. Blocking: call from a worker thread."""
    deadline = time.monotonic() + timeout_seconds
    sqlite = engine.dialect.name == "sqlite"
    with engine.connect() as connection:
        raw = connection.connection.dbapi_connection
        if sqlite:
            raw.set_progress_handler(lambda: time.monotonic() > deadline, 1_000)
        try:
            result = connection.exec_driver_sql(sql)
            return Rows(list(result.keys()), [list(row) for row in result.fetchmany(limit)])
        except OperationalError as exc:
            if sqlite and "interrupted" in str(exc).lower():
                raise QueryTimeout(f"stopped after {timeout_seconds:g}s") from exc
            raise
        finally:
            if sqlite:
                raw.set_progress_handler(None, 0)


def schema_drift(engine: Engine, tables: dict[str, set[str]]) -> list[str]:
    """Tables and columns the layer describes but the database lacks.

    The semantic layer comes from the models, not the database, so this catches the seam where
    the two have drifted apart (a renamed column, a missing migration).
    """
    inspector = inspect(engine)
    existing = set(inspector.get_table_names())
    problems = []
    for table, columns in sorted(tables.items()):
        if table not in existing:
            problems.append(f"table {table!r} is missing from the database")
            continue
        present = {column["name"] for column in inspector.get_columns(table)}
        problems += [
            f"column {table}.{column} is missing from the database"
            for column in sorted(columns)
            if column not in present
        ]
    return problems
