"""The audit log: one JSON object per line for every tool call, resource read and prompt, every
bearer token refused, and every Claude Code hook decision.

Each record says when the call arrived (UTC), who called (the client and its scopes, or the local
user over stdio), what they asked for (the tool and its arguments, the resource or the prompt),
what was decided (ok, refused, denied or error, and why), what ran (the SQL after the guard, the
tables, the default filters added), how many rows came back, and how long it took. It never
holds result rows, or tokens.

Outcomes: "ok"; "refused" when the SQL guard turned a query down; "denied" when the caller lacks
the scope, or a token is refused; "error" for anything else that failed. Hook records use the
hook's own decision instead (see hooks.py).

Write it to a file, which is reopened when it's moved (so logrotate works), or to stderr. Never
stdout: over stdio, stdout carries the protocol.

This module uses only the standard library, so the Claude Code hooks can write to the log
without loading the MCP server; the server's middleware lives in middleware.py.
"""

import getpass
import hashlib
import json
import logging
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from logging.handlers import WatchedFileHandler
from pathlib import Path
from typing import Any

from semantido_mcp import __version__

FIELD_ORDER = (
    "ts", "event", "name", "outcome", "reason", "caller", "client_id", "scopes", "transport",
    "client_ip", "request_id", "session_id", "arguments", "sql", "tables", "applied_filters",
    "rows", "truncated", "duration_ms", "layer", "version",
)  # fmt: skip
MAX_ARGUMENT_CHARS = 10_000

current: ContextVar[dict[str, Any] | None] = ContextVar("semantido_mcp_audit", default=None)


def note(**facts: Any) -> None:
    """Add facts to the audit record of the call in progress. Does nothing when there is no
    audit log, or outside a call."""
    if (record := current.get()) is not None:
        record.update(facts)


def fingerprint(token: str) -> str:
    """A short, non-reversible label for a token, so logs can tell attempts apart."""
    return hashlib.sha256(token.encode()).hexdigest()[:12]


class AuditLog:
    """Where audit records go: a file path (JSON lines) or "-" for stderr."""

    def __init__(self, destination: str, *, layer: str) -> None:
        if destination == "-":
            self._handler: logging.Handler = logging.StreamHandler(sys.stderr)
        else:
            Path(destination).parent.mkdir(parents=True, exist_ok=True)
            self._handler = WatchedFileHandler(destination, encoding="utf-8")
        self._handler.setFormatter(logging.Formatter("%(message)s"))
        self.layer = layer

    def write(self, record: dict[str, Any]) -> None:
        record = {"ts": now(), **record, "layer": self.layer, "version": __version__}
        ordered = {key: record[key] for key in FIELD_ORDER if key in record}
        ordered |= {key: value for key, value in record.items() if key not in ordered}
        line = json.dumps(ordered, default=str, ensure_ascii=False, separators=(",", ":"))
        self._handler.handle(logging.makeLogRecord({"msg": line, "levelno": logging.INFO}))

    def refused_token(self, token: str) -> None:
        """A bearer token no check accepted: logged by fingerprint, never the token itself."""
        self.write(
            {
                "event": "auth",
                "outcome": "denied",
                "reason": "unknown, expired or wrongly addressed token",
                "token_fingerprint": fingerprint(token),
            }
        )

    def close(self) -> None:
        self._handler.close()


def layer_name(models: str | None) -> str:
    """A layer's name in logs and exports: the last part of its models module ("markets")."""
    module = (models or "").partition(":")[0].strip()
    return module.rsplit(".", 1)[-1] or "semantic_layer"


def os_user() -> str:
    try:
        return getpass.getuser()
    except (KeyError, OSError):
        return "unknown"


def trim(value: Any) -> Any:
    if isinstance(value, str) and len(value) > MAX_ARGUMENT_CHARS:
        return value[:MAX_ARGUMENT_CHARS] + f"... [{len(value) - MAX_ARGUMENT_CHARS} more]"
    return value


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
