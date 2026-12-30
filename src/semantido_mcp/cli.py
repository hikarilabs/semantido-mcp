"""Command line: `semantido-mcp [serve]`, `check` and `new-token`.

Flags override SEMANTIDO_MCP_* environment variables and `.env`. Tokens and keys are only read
from the environment or files, so they never show up in a process list.
"""

import argparse
import json
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy.engine import make_url

from semantido_mcp import __version__
from semantido_mcp.errors import StartupError
from semantido_mcp.settings import QUERY_SCOPE, READ_SCOPE, Settings

logger = logging.getLogger("semantido_mcp")

COMMANDS = ("serve", "check", "new-token")
TOP_LEVEL_FLAGS = ("-h", "--help", "--version")


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if not arguments or arguments[0] not in (*COMMANDS, *TOP_LEVEL_FLAGS):
        arguments.insert(0, "serve")
    args = _parser().parse_args(arguments)
    if args.command == "new-token":
        try:
            return new_token(args.client_id, args.scope, args.expires, args.tokens_file)
        except StartupError as exc:
            print(f"semantido-mcp: {exc}", file=sys.stderr)
            return 1

    overrides = {
        key: value
        for key, value in vars(args).items()
        if key in Settings.model_fields and value is not None
    }
    try:
        settings = Settings(**overrides)
    except ValidationError as exc:
        print(f"semantido-mcp: invalid settings\n{exc}", file=sys.stderr)
        return 2
    try:
        return check(settings) if args.command == "check" else serve(settings)
    except (StartupError, FileNotFoundError) as exc:
        print(f"semantido-mcp: {exc}", file=sys.stderr)
        return 1


def serve(settings: Settings) -> int:
    """Serve over stdio (desktop clients) or streamable HTTP (services) until stopped."""
    logging.basicConfig(
        level=settings.log_level, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr
    )
    from semantido_mcp.server import build_server  # FastMCP is slow to import: keep --help fast

    if settings.transport == "stdio":
        if settings.uses_auth:
            logger.info("Token settings don't apply over stdio: the client is the parent process")
            settings = settings.without_auth()
        build_server(settings).run(transport="stdio", show_banner=False)
        return 0
    if not settings.uses_auth:
        logger.warning("Nothing checks callers: serving HTTP without auth on %s", settings.host)
    if not settings.audit_log:
        logger.warning("SEMANTIDO_MCP_AUDIT_LOG is not set: calls aren't audited")
    server = build_server(settings)
    server.run(
        transport="http",
        host=settings.host,
        port=settings.port,
        path=settings.path,
        stateless_http=settings.stateless,
        show_banner=False,
    )
    return 0


def check(settings: Settings) -> int:
    """Lint the layer and, with a database, check the database has what it describes.

    Prints what it finds and returns 1 if the server would refuse to start, so it can gate CI.
    """
    from semantido.lint import Severity, lint_layer

    from semantido_mcp.layer.catalog import Catalog
    from semantido_mcp.layer.loader import load_layer
    from semantido_mcp.sql.database import create_readonly_engine, schema_drift

    layer = load_layer(settings.require_models(), app_dir=settings.app_dir)
    findings = lint_layer(layer)
    errors = [finding for finding in findings if finding.severity is Severity.ERROR]
    print(
        f"{settings.models}: {len(layer.tables)} tables, {len(errors)} lint error(s), "
        f"{len(findings) - len(errors)} warning(s)"
    )
    for finding in findings:
        print(f"  {finding}")

    if settings.tokens_file:
        from semantido_mcp.access.auth import read_tokens_file

        clients = read_tokens_file(settings.tokens_file)  # raises StartupError if it's malformed
        print(f"{settings.tokens_file}: {len(clients)} client(s)")

    drift: list[str] = []
    if settings.database_url:
        engine = create_readonly_engine(settings.database_url)
        try:
            columns = Catalog(layer, dialect=engine.dialect.name).physical_columns()
            drift = schema_drift(engine, columns)
        finally:
            engine.dispose()
        shown = make_url(settings.database_url).render_as_string(hide_password=True)
        print(f"{shown}: " + (f"{len(drift)} problem(s)" if drift else "matches the layer"))
        for problem in drift:
            print(f"  {problem}")
    return 1 if errors or drift else 0


def new_token(
    client_id: str, scopes: list[str] | None, expires: str | None, tokens_file: str | None
) -> int:
    """Issue a token for one client: print it once, and store only its hash."""
    from semantido_mcp.access.auth import (
        Client,
        hash_token,
        parse_expiry,
        read_tokens_file,
        write_tokens_file,
    )
    from semantido_mcp.access.auth import new_token as generate

    try:
        expiry = parse_expiry(expires) if expires else None
    except ValueError as exc:
        raise StartupError(str(exc)) from exc
    token = generate()
    client = Client(
        client_id,
        hash_token(token),
        tuple(scopes or (READ_SCOPE, QUERY_SCOPE)),
        expiry,
    )
    if tokens_file:
        path = Path(tokens_file)
        clients = read_tokens_file(path) if path.exists() else []
        if any(existing.client_id == client_id for existing in clients):
            raise StartupError(
                f"{client_id} already has a token in {path}; remove its entry to replace it"
            )
        write_tokens_file(path, [*clients, client])
        stored = f"Added {client_id} to {path}; restart the server to accept it."
    else:
        stored = "Add this entry to the tokens file's clients:\n" + json.dumps(client.entry())
    print(f"Token for {client_id} (shown once; keep it in the client's secret store):\n{token}")
    print(stored)
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="semantido-mcp",
        description="MCP server for a semantido semantic layer.",
        epilog=(
            "Every option can also be set as a SEMANTIDO_MCP_* environment variable or in .env "
            "(flags win). The HTTP token is read only from SEMANTIDO_MCP_TOKEN."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="command")

    serve_parser = commands.add_parser("serve", help="serve the layer over MCP (the default)")
    _layer_options(serve_parser)
    _query_options(serve_parser)
    _transport_options(serve_parser)
    callers = serve_parser.add_argument_group("callers and audit")
    callers.add_argument(
        "--tokens-file", metavar="FILE", help="per-client tokens (HTTP); see new-token"
    )
    callers.add_argument(
        "--audit-log", metavar="PATH", help='audit log: a file (JSON lines), or "-" for stderr'
    )

    check_parser = commands.add_parser(
        "check",
        help="lint the layer, check the database matches it and the tokens file reads; exit 1 "
        "if the server would refuse to start",
    )
    _layer_options(check_parser)
    check_parser.add_argument("--database-url", metavar="URL", help="SQLAlchemy URL to check")
    check_parser.add_argument("--tokens-file", metavar="FILE", help="tokens file to check")

    token_parser = commands.add_parser(
        "new-token", help="issue a token for one client; only its hash is stored"
    )
    token_parser.add_argument("client_id", help="who the token is for, as the audit log names it")
    token_parser.add_argument(
        "--scope",
        action="append",
        metavar="SCOPE",
        help="a scope to grant; repeat for more (default: semantido:read and semantido:query)",
    )
    token_parser.add_argument(
        "--expires", metavar="DATE", help="YYYY-MM-DD: the token stops working that day (UTC)"
    )
    token_parser.add_argument(
        "--tokens-file", metavar="FILE", help="add the client to this file (created if missing)"
    )
    return parser


def _layer_options(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("the semantic layer")
    group.add_argument(
        "--models",
        metavar="MODULE[:ATTR]",
        help="module that builds the layer; ATTR (default build_layer) is a function returning "
        "a SemanticLayer, a SemanticLayer, or a semantido declarative base",
    )
    group.add_argument("--app-dir", metavar="DIR", help="put DIR on the import path first (.)")
    group.add_argument(
        "--description", metavar="TEXT", help="what the data is, for the instructions"
    )


def _query_options(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("queries (leave --database-url unset for context only)")
    group.add_argument("--database-url", metavar="URL", help="SQLAlchemy URL to run queries on")
    group.add_argument(
        "--dialect", metavar="NAME", help="SQL dialect for check_query without a database"
    )
    group.add_argument("--max-rows", type=int, metavar="N", help="row cap per query (200)")
    group.add_argument(
        "--query-timeout-seconds", type=float, metavar="S", help="per-query time limit (5)"
    )
    group.add_argument(
        "--max-privacy-level",
        metavar="LEVEL",
        help="highest privacy level that can be queried: public, internal (default), "
        "restricted or confidential",
    )
    group.add_argument(
        "--business-timezone", metavar="TZ", help="IANA timezone that decides today (UTC)"
    )
    group.add_argument("--today", metavar="YYYY-MM-DD", help="freeze today, for demos and tests")


def _transport_options(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("transport")
    group.add_argument("--transport", choices=["stdio", "http"], help="stdio (default) or http")
    group.add_argument("--host", help="HTTP host (127.0.0.1)")
    group.add_argument("--port", type=int, help="HTTP port (8100)")
    group.add_argument("--path", help="HTTP path of the MCP endpoint (/mcp)")
    group.add_argument("--log-level", metavar="LEVEL", help="logging level (INFO)")
