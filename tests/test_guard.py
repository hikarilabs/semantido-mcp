"""The SQL guard on its own: what's refused, what's rewritten, what passes."""

import pytest
from semantido import SemanticBase, semantic_table
from semantido.generators.semantic_layer import PrivacyLevel
from sqlalchemy import Column, Integer, String
from sqlalchemy.orm import DeclarativeBase

from semantido_mcp.layer.catalog import Catalog
from semantido_mcp.sql.guard import QueryRejected, SqlGuard

USD_BY_COUNTERPARTY = """
    SELECT c.legal_name, SUM(t.notional * f.usd_per_unit) AS usd
    FROM trades t
    JOIN counterparties c ON c.counterparty_id = t.counterparty_id
    JOIN fx_rates f ON f.currency = t.currency AND f.rate_date = t.trade_date
    GROUP BY c.legal_name
"""


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("DELETE FROM trades", "only read-only SELECT"),
        ("UPDATE trades SET notional = 0", "only read-only SELECT"),
        ("DROP TABLE trades", "only read-only SELECT"),
        ("PRAGMA table_info(trades)", "only read-only SELECT"),
        ("ATTACH DATABASE 'other.db' AS other", "only read-only SELECT"),
        ("SELECT 1; SELECT 2", "exactly one SELECT"),
        ("SELECT FROM WHERE", "could not parse"),
        ("SELECT * FROM positions", "unknown table 'positions'"),
        ("SELECT relationship_manager_email FROM counterparties", "is confidential"),
        ("SELECT * FROM counterparties", "SELECT \\* would include"),
        (
            "SELECT SUM(t.notional) FROM trades t JOIN trade_legs l ON l.trade_id = t.trade_id",
            "adds up trades values after joining trade_legs",
        ),
        (
            "SELECT COUNT(t.trade_id) FROM trades t JOIN trade_legs l USING (trade_id)",
            "counted once per trade_legs row",
        ),
        # The database's today isn't the business calendar's: relative dates need resolve_period.
        ("SELECT COUNT(*) FROM trades WHERE trade_date = CURRENT_DATE", "CURRENT_DATE reads the"),
        (
            "SELECT COUNT(*) FROM trades WHERE trade_date >= date('now', 'start of month')",
            r"DATE\('now', 'start of month'\) reads the database clock",
        ),
        (
            "SELECT COUNT(*) FROM trades WHERE strftime('%Y-%m', trade_date) = "
            "strftime('%Y-%m', 'now')",
            r"STRFTIME\('%Y-%m', 'now'\) reads",
        ),
        (
            "SELECT COUNT(*) FROM trades WHERE trade_date >= DATE(CURRENT_TIMESTAMP)",
            r"DATE\(CURRENT_TIMESTAMP\) reads",  # the whole call, not just the clock inside it
        ),
        ("SELECT julianday('now') - julianday(MAX(trade_date)) FROM trades", "resolve_period"),
    ],
)
def test_refuses(guard: SqlGuard, sql: str, reason: str) -> None:
    with pytest.raises(QueryRejected, match=reason):
        guard.check(sql, limit=100)


@pytest.mark.parametrize(
    "sql",
    [
        USD_BY_COUNTERPARTY,
        "SELECT SUM(l.notional) FROM trades t JOIN trade_legs l ON l.trade_id = t.trade_id",
        "SELECT COUNT(DISTINCT t.trade_id) FROM trades t JOIN trade_legs l USING (trade_id)",
        # Aggregating trades before the join is the fix the refusal message asks for.
        "WITH irs AS (SELECT trade_id, notional FROM trades WHERE asset_class = 'IR') "
        "SELECT SUM(notional) FROM irs WHERE trade_id IN (SELECT trade_id FROM trade_legs)",
        "SELECT legal_name, country FROM counterparties",
        "SELECT strftime('%Y-%m', trade_date) AS month, COUNT(*) FROM trades GROUP BY month",
        # Explicit dates are fine, and so is the word "now" outside a date function.
        "SELECT COUNT(*) FROM trades WHERE trade_date BETWEEN '2026-12-01' AND '2026-12-16'",
        "SELECT COUNT(*) FROM trades WHERE status <> 'now'",
    ],
)
def test_allows(guard: SqlGuard, sql: str) -> None:
    guard.check(sql, limit=100)


def test_default_filters_are_applied_wherever_the_table_appears(guard: SqlGuard) -> None:
    guarded = guard.check(
        "SELECT t.trade_id FROM trades t WHERE t.trade_id IN (SELECT trade_id FROM trades)",
        limit=100,
    )
    assert guarded.applied_filters == {"trades": ["status <> 'CANCELLED'"]}
    assert guarded.sql.count("status <> 'CANCELLED'") == 2


def test_row_cap_keeps_a_smaller_limit_and_lowers_a_larger_one(guard: SqlGuard) -> None:
    assert guard.check("SELECT trade_id FROM trades LIMIT 5", limit=100).sql.endswith("LIMIT 5")
    assert guard.check("SELECT trade_id FROM trades LIMIT 5000", limit=100).sql.endswith(
        "LIMIT 100"
    )
    assert guard.check("SELECT trade_id FROM trades", limit=100).sql.endswith("LIMIT 100")


# A layer whose names aren't lower case: SQL identifiers match them without regard to case, so the
# guard must too, or a confidential column could be read by writing its name in lower case.
class MixedCaseBase(SemanticBase, DeclarativeBase):
    pass


@semantic_table(
    description="Books on the shelf; one row per book.", sql_filters=["Status <> 'LOST'"]
)
class Book(MixedCaseBase):
    __tablename__ = "Books"

    Book_ID = Column(Integer, primary_key=True)
    Status = Column(String(10))
    Owner_Email = Column(String(200))

    Owner_Email_privacy_level = PrivacyLevel.CONFIDENTIAL


@pytest.fixture(scope="module")
def mixed_case_guard() -> SqlGuard:
    return SqlGuard(Catalog(MixedCaseBase.sync_semantic_layer(), dialect="sqlite"))


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT owner_email FROM books",
        'SELECT "Owner_Email" FROM "Books"',
        "SELECT COUNT(*) FROM BOOKS WHERE OWNER_EMAIL LIKE '%@example.org'",
    ],
)
def test_privacy_holds_whatever_the_case(mixed_case_guard: SqlGuard, sql: str) -> None:
    with pytest.raises(QueryRejected, match=r"Books\.Owner_Email is confidential"):
        mixed_case_guard.check(sql, limit=10)


def test_tables_and_filters_match_whatever_the_case(mixed_case_guard: SqlGuard) -> None:
    guarded = mixed_case_guard.check(
        "SELECT COUNT(*) FROM books b WHERE b.status = 'NEW'", limit=10
    )
    assert guarded.tables == ["Books"]
    assert guarded.applied_filters == {"Books": ["Status <> 'LOST'"]}
    assert "FROM books WHERE (Status <> 'LOST')) AS b" in guarded.sql
    with pytest.raises(QueryRejected, match="unknown table 'shelves'; available tables: Books"):
        mixed_case_guard.check("SELECT 1 FROM shelves", limit=10)


def test_a_confidential_column_is_refused_by_its_database_name() -> None:
    """The Python attribute may have another name; agents write the database's."""

    class Base(SemanticBase, DeclarativeBase):
        pass

    @semantic_table(description="People; one row per person.")
    class Person(Base):
        __tablename__ = "people"

        person_id = Column(Integer, primary_key=True)
        tax_id = Column("tax_ref", String(20))
        tax_id_privacy_level = PrivacyLevel.CONFIDENTIAL

    catalog = Catalog(Base.sync_semantic_layer(), dialect="sqlite")
    assert catalog.columns("people") == {"person_id", "tax_ref"}
    with pytest.raises(QueryRejected, match="is confidential"):
        SqlGuard(catalog).check("SELECT tax_ref FROM people", limit=100)
