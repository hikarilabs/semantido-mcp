"""What an agent's SQL must pass before it reaches the database.

1. One statement, and a read-only query (no DML, DDL, PRAGMA, ATTACH, ...).
2. Only tables the semantic layer knows.
3. No reading the database clock (CURRENT_DATE, date('now')): the database's today isn't the
   business calendar's, so relative periods come from the resolve_period tool instead.
4. No columns above the allowed privacy level, and no SELECT * where it would expose one.
5. No SUM/AVG/COUNT over one-side columns after a one-to-many join (the fan-out that double
   counts), checked per query scope, so pre-aggregating in a subquery or CTE passes.
6. Every table's default sql_filters are applied by rewriting it to a filtered subquery.
7. A row cap.
"""

import logging
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.errors import ParseError
from sqlglot.optimizer.scope import traverse_scope

from semantido_mcp.errors import StartupError
from semantido_mcp.layer.catalog import Catalog

logger = logging.getLogger(__name__)

# SQLAlchemy dialect name -> sqlglot dialect name, where they differ.
SQLGLOT_DIALECTS = {"postgresql": "postgres", "mssql": "tsql"}

_FORBIDDEN = tuple(
    getattr(exp, name)
    for name in (
        "Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "Command",
        "Pragma", "Attach", "Detach", "Transaction", "Commit", "Rollback",
    )
    if hasattr(exp, name)
)  # fmt: skip

_CLOCK = tuple(
    getattr(exp, name)
    for name in (
        "CurrentDate", "CurrentDatetime", "CurrentTime", "CurrentTimestamp", "CurrentTimestampLTZ",
    )
    if hasattr(exp, name)
)  # fmt: skip


class QueryRejected(Exception):
    pass


@dataclass(frozen=True)
class GuardedQuery:
    sql: str
    tables: list[str]
    applied_filters: dict[str, list[str]]


class SqlGuard:
    def __init__(self, catalog: Catalog) -> None:
        self.catalog = catalog
        # No dialect (context only, none configured) means sqlglot's own, generic SQL.
        self.dialect = SQLGLOT_DIALECTS.get(catalog.dialect, catalog.dialect) or None
        if self.dialect:
            try:
                Dialect.get_or_raise(self.dialect)
            except ValueError as exc:
                raise StartupError(
                    f"the SQL guard can't parse {catalog.dialect!r} SQL: sqlglot has no such "
                    "dialect (it knows sqlite, postgres, mysql, snowflake, bigquery, duckdb, "
                    "tsql, ...)"
                ) from exc

    def check(self, sql: str, *, limit: int) -> GuardedQuery:
        tree = self._parse_one_query(sql)
        ctes = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
        tables = self._physical_tables(tree, ctes)
        self._check_clock(tree)
        self._check_privacy(tree, tables)
        self._check_fan_out(tree, ctes)
        applied = self._apply_filters(tree, ctes)
        return GuardedQuery(self._cap(tree, limit).sql(dialect=self.dialect), tables, applied)

    def _parse_one_query(self, sql: str) -> exp.Expression:
        try:
            statements = [s for s in sqlglot.parse(sql, read=self.dialect) if s is not None]
        except ParseError as exc:
            reason = str(exc).splitlines()[0]
            raise QueryRejected(f"could not parse the SQL ({reason})") from exc
        if len(statements) != 1:
            raise QueryRejected("send exactly one SELECT statement")
        tree = statements[0]
        if not isinstance(tree, exp.Query) or tree.find(*_FORBIDDEN):
            raise QueryRejected("only read-only SELECT queries are allowed")
        return tree

    def _physical_tables(self, tree: exp.Expression, ctes: set[str]) -> list[str]:
        """The layer's names for the tables the query reads (CTEs aside)."""
        found = set()
        for table in tree.find_all(exp.Table):
            if table.name.lower() in ctes:
                continue
            if (name := self.catalog.table_key(table.name)) is None:
                known = ", ".join(self.catalog.table_names())
                raise QueryRejected(f"unknown table {table.name!r}; available tables: {known}")
            found.add(name)
        return sorted(found)

    def _check_clock(self, tree: exp.Expression) -> None:
        call = tree.find(*_CLOCK)
        if call is None:
            now = next(
                (
                    literal
                    for literal in tree.find_all(exp.Literal)
                    if literal.is_string
                    and literal.this.strip().lower() == "now"
                    and literal.find_ancestor(exp.Func)
                ),
                None,
            )
            call = now.find_ancestor(exp.Func) if now else None
        # Report the whole call, as the agent wrote it: STRFTIME('%Y-%m', 'now'). Newer sqlglot
        # versions parse that 'now' into CURRENT_TIMESTAMP AT TIME ZONE 'UTC' inside the call.
        while call is not None and isinstance(call.parent, (exp.Func, exp.AtTimeZone)):
            call = call.parent
        if call is not None:
            raise QueryRejected(
                f"{call.sql(dialect=self.dialect)} reads the database clock, which isn't the "
                "business calendar. Call resolve_period for relative dates and use the filters "
                "it returns."
            )

    def _check_privacy(self, tree: exp.Expression, tables: list[str]) -> None:
        # Keyed in lower case: databases match unquoted identifiers without regard to case, so a
        # column the layer calls Owner_Email must also be refused when written owner_email.
        blocked = {
            column.lower(): (table, column, level)
            for table in tables
            for column, level in self.catalog.blocked_columns(table).items()
        }
        if not blocked:
            return
        table, column, level = next(iter(blocked.values()))
        for select in tree.find_all(exp.Select):
            for projection in select.expressions:
                if isinstance(projection, exp.Star) or (
                    isinstance(projection, exp.Column) and isinstance(projection.this, exp.Star)
                ):
                    raise QueryRejected(
                        f"SELECT * would include {table}.{column}, which is {level}; "
                        "list the columns you need"
                    )
        for node in tree.find_all(exp.Column):
            if hit := blocked.get(node.name.lower()):
                raise QueryRejected(
                    f"{hit[0]}.{hit[1]} is {hit[2]} and can't be queried through this server"
                )

    def _check_fan_out(self, tree: exp.Expression, ctes: set[str]) -> None:
        one_to_many = self.catalog.one_to_many()
        try:
            scopes = traverse_scope(tree)
        except Exception:  # unusual SQL the scope analyser can't follow: don't block on it
            logger.warning("Skipping fan-out check: could not analyse query scopes")
            return
        for scope in scopes:
            sources = {
                alias.lower(): name
                for alias, source in scope.sources.items()
                if isinstance(source, exp.Table)
                and source.name.lower() not in ctes
                and (name := self.catalog.table_key(source.name))
            }
            present = set(sources.values())
            fanned = {
                one: sorted(many for (side, many) in one_to_many if side == one and many in present)
                for one in present
            }
            fanned = {table: many for table, many in fanned.items() if many}
            if not fanned:
                continue
            for aggregate in scope.expression.find_all(exp.Sum, exp.Avg, exp.Count):
                if aggregate.find_ancestor(exp.Select) is not scope.expression:
                    continue  # belongs to a nested query, which has its own scope
                if isinstance(aggregate, exp.Count) and aggregate.find(exp.Distinct):
                    continue
                for column in aggregate.find_all(exp.Column):
                    table = self._owner(column, sources)
                    if table in fanned:
                        many = fanned[table]
                        raise QueryRejected(
                            f"{aggregate.sql(dialect=self.dialect)} adds up {table} values after "
                            f"joining {', '.join(many)} (one-to-many), so each {table} row is "
                            f"counted once per {many[0]} row. Aggregate {table} before the join "
                            "(in a subquery or CTE), or aggregate the many side instead."
                        )

    def _owner(self, column: exp.Column, sources: dict[str, str]) -> str | None:
        if column.table:
            return sources.get(column.table.lower())
        name = column.name.lower()
        owners = [
            table
            for table in set(sources.values())
            if name in {known.lower() for known in self.catalog.columns(table)}
        ]
        return owners[0] if len(owners) == 1 else None

    def _apply_filters(self, tree: exp.Expression, ctes: set[str]) -> dict[str, list[str]]:
        applied: dict[str, list[str]] = {}
        for table in list(tree.find_all(exp.Table)):
            if table.name.lower() in ctes or (name := self.catalog.table_key(table.name)) is None:
                continue
            if not (filters := self.catalog.sql_filters(name)):
                continue
            condition = " AND ".join(f"({sql_filter})" for sql_filter in filters)
            source = table.copy()  # as the SQL wrote it: quoting and schema kept
            source.set("alias", None)
            filtered = sqlglot.parse_one(
                f"SELECT * FROM {source.sql(dialect=self.dialect)} WHERE {condition}",
                read=self.dialect,
            )
            alias = exp.TableAlias(this=exp.to_identifier(table.alias_or_name))
            table.replace(exp.Subquery(this=filtered, alias=alias))
            applied[name] = filters
        return applied

    @staticmethod
    def _cap(tree: exp.Expression, limit: int) -> exp.Expression:
        current = tree.args.get("limit")
        literal = current.expression if current is not None else None
        if isinstance(literal, exp.Literal) and literal.is_int and int(literal.this) <= limit:
            return tree
        return tree.limit(limit)
