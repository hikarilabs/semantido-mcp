"""The semantido MCP server.

Start-up fails fast if the layer doesn't lint clean or, when a database is set, if the database
has drifted from the layer, so a broken layer never reaches an agent.

What it serves:

- Tools, for agents (all read-only): list_tables, search_schema, describe_table, resolve_period
  and check_query, plus run_query when a database is set. Without one the server is context
  only and never connects to a database.
- Resources, for hosts that attach context themselves: the whole layer as Markdown, JSON and
  Apache Ossie YAML, the concepts, one page per table, and the lint report.
- A prompt, answer_data_question, with the same workflow as the server instructions.

Over HTTP, callers can be checked (see auth.py): each needs the read scope for the layer and the
query scope for run_query, and sees only what it may use. With an audit log set, every call,
read and refused token is recorded (see audit.py).
"""

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import require_scopes
from semantido import SemanticLayer
from semantido.lint import Severity, lint_layer
from sqlalchemy import Engine
from sqlalchemy.exc import DBAPIError
from starlette.requests import Request
from starlette.responses import JSONResponse

from semantido_mcp import __version__, audit, periods
from semantido_mcp.audit import AuditLog, layer_name
from semantido_mcp.auth import build_auth
from semantido_mcp.catalog import Catalog
from semantido_mcp.database import QueryTimeout, Rows, create_readonly_engine, fetch, schema_drift
from semantido_mcp.errors import StartupError
from semantido_mcp.guard import GuardedQuery, QueryRejected, SqlGuard
from semantido_mcp.loader import load_layer
from semantido_mcp.middleware import AuditMiddleware
from semantido_mcp.settings import Settings, get_settings

logger = logging.getLogger(__name__)

READ_ONLY = {"readOnlyHint": True, "idempotentHint": True, "openWorldHint": False}
REFUSALS = (
    "restricted columns, the database clock, double counting across a one-to-many join, "
    "unknown tables"
)


def instructions(catalog: Catalog, *, about: str | None = None) -> str:
    """How the tools fit together, sent to clients when they connect."""
    dialect = catalog.dialect or "SQL"
    if not about:
        names = catalog.table_names()
        listed = ", ".join(names[:20]) + (f" and {len(names) - 20} more" if len(names) > 20 else "")
        about = f"{len(names)} table{'s' if len(names) != 1 else ''} ({listed})"
    steps = (
        "To answer a data question: (1) search_schema with the user's business terms; "
        "(2) describe_table for every table you will query, and follow its rules, joins and "
        "time dimension; (3) if the question names a period or a comparison ('this month', "
        "'vs last quarter', 'in November'), call resolve_period and use the filters it returns, "
        "never your own dates; "
    )
    if catalog.runs_queries:
        return (
            f"Semantic layer over {about} in a read-only {dialect} database. {steps}"
            f"(4) run_query with one {dialect} SELECT that aggregates in SQL. "
            "Compute comparisons, shares and percentage changes inside that same query; use "
            "arithmetic tools only to combine results that are already final. Default filters "
            "and privacy rules are enforced by the server, and queries that would double count "
            "across a one-to-many join are refused with the reason: fix and retry."
        )
    return (
        f"Semantic layer over {about} for a {dialect} database. This server doesn't run "
        f"queries. {steps}(4) check_query with one {dialect} SELECT that aggregates in SQL, "
        "then run the SQL it returns (it adds the default filters) with your own database "
        "tool. Compute comparisons, shares and percentage changes inside that same query. "
        "Queries that read restricted columns or the database clock, or that would double "
        "count across a one-to-many join, come back refused with the reason: fix and check "
        "again."
    )


def ossie_model_name(models: str | None) -> str:
    """Name for the Apache Ossie export: the last part of the models module ("markets")."""
    return layer_name(models)


def build_server(
    settings: Settings | None = None,
    *,
    layer: SemanticLayer | None = None,
    engine: Engine | None = None,
) -> FastMCP:
    """The MCP server for one semantic layer.

    The layer comes from `settings.models` unless one is given, and the database from
    `settings.database_url` unless an engine is given. With no database the server is context
    only: no run_query, and nothing connects to a database.
    """
    settings = settings or get_settings()
    if layer is None:
        layer = load_layer(settings.require_models(), app_dir=settings.app_dir)
    findings = lint_layer(layer)
    if errors := [f for f in findings if f.severity is Severity.ERROR]:
        raise StartupError("Semantic layer failed lint:\n" + "\n".join(map(str, errors)))
    for warning in findings:
        logger.warning("semantido lint: %s", warning)

    if engine is None and settings.database_url:
        engine = create_readonly_engine(settings.database_url)
    runs_queries = engine is not None
    catalog = Catalog(
        layer,
        dialect=engine.dialect.name if engine is not None else (settings.dialect or ""),
        max_privacy_level=settings.max_privacy_level,
        runs_queries=runs_queries,
    )
    if engine is not None and (drift := schema_drift(engine, catalog.physical_columns())):
        raise StartupError("Database doesn't match the semantic layer:\n- " + "\n- ".join(drift))

    guard = SqlGuard(catalog)
    dialect = catalog.dialect or "SQL"
    guidance = instructions(catalog, about=settings.description)
    model_name = ossie_model_name(settings.models)

    # Callers and the audit log. With token checks on, every component needs a scope: the read
    # scope for the layer, the query scope for run_query. A caller can't see what it can't use.
    audit_log = AuditLog(settings.audit_log, layer=model_name) if settings.audit_log else None
    callers = build_auth(settings, on_refused=audit_log.refused_token if audit_log else None)
    reads = require_scopes(settings.read_scope) if callers else None
    queries = require_scopes(settings.query_scope) if callers else None
    known: set[str] = set()  # filled in below, once everything is registered
    server = FastMCP(
        "semantido",
        instructions=guidance,
        version=__version__,
        auth=callers,
        middleware=[AuditMiddleware(audit_log, known=known)] if audit_log else None,
        mask_error_details=True,
    )

    # Tools ---------------------------------------------------------------------------------

    def known_table(table: str) -> str:
        if (name := catalog.table_key(table)) is None:
            raise ToolError(f"unknown table {table!r}; tables: {', '.join(catalog.table_names())}")
        return name

    async def list_tables() -> list[dict[str, Any]]:
        """List tables: what a row means, its business concept, time axis and default filters."""
        return catalog.summaries()

    async def search_schema(query: str, limit: int = 8) -> list[dict[str, Any]]:
        """Find tables, columns and business concepts for business terms such as "client exposure".

        Matches names, synonyms, example values, concepts and descriptions; best match first.
        """
        return catalog.search(query, limit=max(1, min(limit, 25)))

    async def describe_table(table: str) -> str:
        """Everything needed to query one table correctly. Call it for each table before querying.

        Columns with meanings, rules and example values; joins with cardinality; the time axis;
        default filters; columns that can't be queried; and the business concepts involved.
        """
        return catalog.describe(known_table(table))

    async def execute(sql: str, limit: int) -> tuple[GuardedQuery, Rows]:
        """Guard, then run, one query; every problem becomes a ToolError the agent can act on."""
        if engine is None:  # unreachable: run_query only exists when there's a database
            raise ToolError("this server has no database; use check_query")
        try:
            guarded = guard.check(sql, limit=limit)
        except QueryRejected as exc:
            audit.note(outcome="refused", reason=str(exc))
            raise ToolError(f"Query refused: {exc}") from exc
        audit.note(sql=guarded.sql, tables=guarded.tables, applied_filters=guarded.applied_filters)
        try:
            rows = await asyncio.to_thread(
                fetch,
                engine,
                guarded.sql,
                limit=limit,
                timeout_seconds=settings.query_timeout_seconds,
            )
        except QueryTimeout as exc:
            raise ToolError(f"Query {exc}: filter or aggregate more.") from exc
        except DBAPIError as exc:
            raise ToolError(f"Database error: {exc.orig}") from exc
        audit.note(rows=len(rows.rows))
        return guarded, rows

    async def resolve_period(
        table: str, period: str, compare: periods.Compare = "previous"
    ) -> dict[str, Any]:
        """Exact dates and SQL filters for a period on a table's time axis, plus what to compare
        it with. Call it whenever a question names a period or a comparison.

        period: "this month", "last quarter", "year to date", "last 30 days", "2026-11",
        "November 2026", "2026-Q4", "2026-11-01..2026-11-15", ...
        compare: "previous" (the period before; like for like when this one is incomplete),
        "same_period_last_year", or "none".

        A period that runs past the last day with data stops there and is marked incomplete,
        and is compared with the same days of the previous one, not the whole of it.
        """
        name = known_table(table)
        if (axis := catalog.time_dimension(name)) is None:
            dated = [
                f"{other} ({found[0]})"
                for other in catalog.table_names()
                if (found := catalog.time_dimension(other))
            ]
            raise ToolError(
                f"{name} has no time dimension; filter on a related table that has one: "
                + (", ".join(dated) or "none of the tables has one")
            )
        column, data_type, grain = axis
        data_from = data_through = None
        if runs_queries:
            _, bounds = await execute(f"SELECT MIN({column}), MAX({column}) FROM {name}", 1)
            data_from, data_through = (periods.as_date(value) for value in bounds.rows[0])
        today = settings.current_date()
        try:
            resolved = periods.resolve(
                period,
                today=today,
                data_from=data_from,
                data_through=data_through,
                compare=compare,
            )
        except periods.PeriodError as exc:
            raise ToolError(str(exc)) from exc

        def dates(span: periods.Period) -> dict[str, Any]:
            return {
                "label": span.label,
                "start": span.start.isoformat(),
                "end": span.end.isoformat(),
                "days": span.days,
                "filter": periods.predicate(column, data_type, span),
            }

        notes = list(resolved.notes)
        if not runs_queries:
            notes.append(
                "No database is connected here, so the period isn't cut to the last day with "
                "data: check how far the data goes before calling the period complete."
            )
        notes.append(
            f"Use these filters in {'run_query' if runs_queries else 'your SQL'} rather than "
            "your own dates (prefix the column with your table alias if you use one). For a "
            "comparison, compute both periods and the change in ONE SELECT: SUM(CASE WHEN "
            "<period filter> THEN <measure> END) next to SUM(CASE WHEN <comparison filter> "
            "THEN <measure> END)."
        )
        main, other = resolved.period, resolved.comparison
        return {
            "table": name,
            "time_dimension": column,
            "grain": grain,
            "today": today.isoformat(),
            "data_from": data_from.isoformat() if data_from else None,
            "data_through": data_through.isoformat() if data_through else None,
            "period": {**dates(main), "complete": main.complete},
            "comparison": {**dates(other), "basis": resolved.basis} if other else None,
            "notes": notes,
        }

    async def check_query(sql: str) -> dict[str, Any]:
        try:
            guarded = guard.check(sql, limit=settings.max_rows)
        except QueryRejected as exc:
            audit.note(outcome="refused", reason=str(exc))
            return {
                "allowed": False,
                "reason": str(exc),
                "sql": None,
                "tables": [],
                "applied_filters": {},
            }
        audit.note(sql=guarded.sql, tables=guarded.tables, applied_filters=guarded.applied_filters)
        return {
            "allowed": True,
            "reason": None,
            "sql": guarded.sql,
            "tables": guarded.tables,
            "applied_filters": guarded.applied_filters,
        }

    async def run_query(sql: str, max_rows: int = 100) -> dict[str, Any]:
        cap = max(1, min(max_rows, settings.max_rows))
        guarded, result = await execute(sql, cap + 1)
        row_count, truncated = min(len(result.rows), cap), len(result.rows) > cap
        audit.note(rows=row_count, truncated=truncated)
        return {
            "columns": result.columns,
            "rows": result.rows[:cap],
            "row_count": row_count,
            "truncated": truncated,
            "applied_filters": guarded.applied_filters,
        }

    for tool in (list_tables, search_schema, describe_table, resolve_period):
        server.tool(tool, annotations=READ_ONLY, auth=reads)
    server.tool(
        check_query,
        annotations=READ_ONLY,
        auth=reads,
        description=(
            f"Check one {dialect} SELECT without running it. Returns allowed=true with the SQL "
            "run_query would run (default filters added, row cap), the tables it reads and the "
            "filters applied; or allowed=false with the reason it's refused "
            f"({REFUSALS})."
            if runs_queries
            else f"Check one {dialect} SELECT before you run it with your own database tool. "
            "Returns allowed=true with the SQL to run (default filters added, at most "
            f"{settings.max_rows} rows), the tables it reads and the filters applied; or "
            f"allowed=false with the reason it's refused ({REFUSALS}). This server doesn't run "
            "queries."
        ),
    )
    if runs_queries:
        server.tool(
            run_query,
            annotations=READ_ONLY,
            auth=queries,
            description=(
                f"Run one read-only {dialect} SELECT and return its rows "
                f"(at most {settings.max_rows}). "
                "Default filters are applied for you and listed in applied_filters. Queries that "
                "touch restricted columns, read the database clock (use resolve_period for "
                "relative dates), or would double count across a one-to-many join are refused "
                "with the reason."
            ),
        )

    # Resources: the same content, for hosts that attach context themselves ------------------

    documents: list[tuple[str, str, str, str, str, Callable[[], str]]] = [
        (
            "semantido://layer",
            "layer",
            "Semantic layer",
            "text/markdown",
            "The whole layer as Markdown: tables, columns, joins, rules and concepts.",
            catalog.layer_markdown,
        ),
        (
            "semantido://layer.json",
            "layer-json",
            "Semantic layer (JSON)",
            "application/json",
            "The whole layer as semantido's JSON, for programs.",
            catalog.layer_json,
        ),
        (
            "semantido://concepts",
            "concepts",
            "Business concepts",
            "text/markdown",
            "The concept registry: definitions, synonyms, grain, and how concepts relate.",
            catalog.concepts_markdown,
        ),
        (
            "semantido://ossie.yaml",
            "ossie",
            "Apache Ossie model",
            "application/yaml",
            "The layer as an Apache Ossie semantic model, for BI tools and catalogs.",
            lambda: catalog.ossie_yaml(model_name),
        ),
        (
            "semantido://lint",
            "lint",
            "Lint report",
            "text/markdown",
            "semantido lint findings for this layer (errors stop the server starting).",
            lambda: Catalog.lint_report(findings),
        ),
    ]
    documents += [
        (
            f"semantido://tables/{table}",
            f"table/{table}",
            f"Table {table}",
            "text/markdown",
            f"Everything needed to query {table} correctly; the same as describe_table.",
            _bind(catalog.describe, table),
        )
        for table in catalog.table_names()
    ]
    for uri, name, title, mime_type, description, render in documents:
        server.resource(
            uri, name=name, title=title, mime_type=mime_type, description=description, auth=reads
        )(_static(render))

    # Prompt ---------------------------------------------------------------------------------

    @server.prompt(
        name="answer_data_question",
        title="Answer a data question",
        description=(
            "Answer a business question from the data with this server's tools, in the order "
            "they're meant to be used."
        ),
        auth=reads,
    )
    def answer_data_question(question: str) -> str:
        return f"{guidance}\n\nQuestion: {question}"

    known.update(
        tool.__name__
        for tool in (list_tables, search_schema, describe_table, resolve_period, check_query)
    )
    known.update({"run_query"} if runs_queries else set())
    known.update(uri for uri, *_ in documents)
    known.add("answer_data_question")

    # HTTP health check ----------------------------------------------------------------------

    @server.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> JSONResponse:
        """Unauthenticated liveness check for load balancers and orchestrators."""
        return JSONResponse(
            {
                "status": "ok",
                "version": __version__,
                "database": catalog.dialect if runs_queries else None,
                "runs_queries": runs_queries,
                "tables": len(catalog.table_names()),
                "lint_warnings": len(findings),
                "checks_callers": callers is not None,
                "audit": audit_log is not None,
            }
        )

    return server


def _static(render: Callable[[], str]) -> Callable[[], str]:
    """A plain zero-argument function, so FastMCP registers a static resource."""

    def read() -> str:
        return render()

    return read


def _bind(render: Callable[[str], str], table: str) -> Callable[[], str]:
    return lambda: render(table)
