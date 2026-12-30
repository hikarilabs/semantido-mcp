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

Over HTTP, callers can be checked (see access/auth.py): each needs the read scope for the layer
and the query scope for run_query, and sees only what it may use. With an audit log set, every
call, read and refused token is recorded (see access/audit.py).

This module puts it together; the parts are in tools/, resources.py and prompts.py.
"""

import logging

from fastmcp import FastMCP
from fastmcp.server.auth import require_scopes
from semantido import SemanticLayer
from semantido.lint import Severity, lint_layer
from sqlalchemy import Engine
from starlette.requests import Request
from starlette.responses import JSONResponse

from semantido_mcp import __version__, prompts, resources, tools
from semantido_mcp.access.audit import AuditLog, layer_name
from semantido_mcp.access.auth import build_auth
from semantido_mcp.access.middleware import AuditMiddleware
from semantido_mcp.context import ServerContext
from semantido_mcp.errors import StartupError
from semantido_mcp.layer.catalog import Catalog
from semantido_mcp.layer.loader import load_layer
from semantido_mcp.settings import Settings, get_settings
from semantido_mcp.sql.database import create_readonly_engine, schema_drift
from semantido_mcp.sql.guard import SqlGuard

logger = logging.getLogger(__name__)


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
    catalog = Catalog(
        layer,
        dialect=engine.dialect.name if engine is not None else (settings.dialect or ""),
        max_privacy_level=settings.max_privacy_level,
        runs_queries=engine is not None,
    )
    if engine is not None and (drift := schema_drift(engine, catalog.physical_columns())):
        raise StartupError("Database doesn't match the semantic layer:\n- " + "\n- ".join(drift))

    context = ServerContext(
        settings=settings,
        catalog=catalog,
        guard=SqlGuard(catalog),
        findings=findings,
        engine=engine,
    )
    guidance = prompts.instructions(catalog, about=settings.description)

    # Callers and the audit log. With token checks on, every component needs a scope: the read
    # scope for the layer, the query scope for run_query. A caller can't see what it can't use.
    audit_log = (
        AuditLog(settings.audit_log, layer=layer_name(settings.models))
        if settings.audit_log
        else None
    )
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

    known |= tools.register(server, context, reads=reads, queries=queries)
    known |= resources.register(server, context, auth=reads)
    known |= prompts.register(server, guidance, auth=reads)

    @server.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> JSONResponse:
        """Unauthenticated liveness check for load balancers and orchestrators."""
        return JSONResponse(
            {
                "status": "ok",
                "version": __version__,
                "database": catalog.dialect if context.runs_queries else None,
                "runs_queries": context.runs_queries,
                "tables": len(catalog.table_names()),
                "lint_warnings": len(findings),
                "checks_callers": callers is not None,
                "audit": audit_log is not None,
            }
        )

    return server
