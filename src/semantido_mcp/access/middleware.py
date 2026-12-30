"""The server side of the audit log: middleware that writes one record per tool call, resource
read and prompt. The log itself is in audit.py."""

import time
from typing import Any

from fastmcp.exceptions import NotFoundError
from fastmcp.server.dependencies import get_access_token, get_http_request
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext

from semantido_mcp.access.audit import AuditLog, current, now, os_user, trim


class AuditMiddleware(Middleware):
    """Writes one audit record per tool call, resource read and prompt."""

    def __init__(self, log: AuditLog, *, known: set[str]) -> None:
        """`known` holds the names of every tool, resource and prompt the server has, so a call
        to one the caller can't see is recorded as denied, not as a mistake."""
        self._log = log
        self._known = known

    async def on_call_tool(self, context: MiddlewareContext, call_next: CallNext) -> Any:
        message = context.message
        return await self._audited(
            context, call_next, "tool", message.name, dict(message.arguments or {})
        )

    async def on_read_resource(self, context: MiddlewareContext, call_next: CallNext) -> Any:
        return await self._audited(context, call_next, "resource", str(context.message.uri), None)

    async def on_get_prompt(self, context: MiddlewareContext, call_next: CallNext) -> Any:
        message = context.message
        return await self._audited(
            context, call_next, "prompt", message.name, dict(message.arguments or {})
        )

    async def _audited(
        self,
        context: MiddlewareContext,
        call_next: CallNext,
        event: str,
        name: str,
        arguments: dict[str, Any] | None,
    ) -> Any:
        record: dict[str, Any] = {"ts": now(), "event": event, "name": name, **_caller(context)}
        if arguments is not None:
            record["arguments"] = {key: trim(value) for key, value in arguments.items()}
        reset = current.set(record)
        started = time.perf_counter()
        try:
            result = await call_next(context)
        except NotFoundError as exc:
            # Components a caller lacks the scope for are hidden, so a call to one looks unknown.
            denied = name in self._known
            record.setdefault("outcome", "denied" if denied else "error")
            record.setdefault("reason", "missing scope" if denied else str(exc))
            raise
        except Exception as exc:
            record.setdefault("outcome", "error")
            record.setdefault("reason", trim(str(exc) or type(exc).__name__))
            raise
        else:
            record.setdefault("outcome", "ok")
            return result
        finally:
            record["duration_ms"] = round((time.perf_counter() - started) * 1000, 1)
            current.reset(reset)
            self._log.write(record)


def _caller(context: MiddlewareContext) -> dict[str, Any]:
    ctx = context.fastmcp_context
    transport = getattr(ctx, "transport", None) if ctx else None
    caller: dict[str, Any] = {
        "transport": transport,
        "request_id": getattr(ctx, "request_id", None) if ctx else None,
    }
    if (token := get_access_token()) is not None:
        return caller | {
            "caller": token.subject or token.client_id,
            "client_id": token.client_id,
            "scopes": sorted(token.scopes),
            "client_ip": _client_ip(),
        }
    if transport in (None, "stdio"):  # the user who started the server, or an in-process client
        return caller | {"caller": f"local:{os_user()}"}
    return caller | {"caller": "anonymous", "client_ip": _client_ip()}


def _client_ip() -> str | None:
    try:
        request = get_http_request()
    except RuntimeError:
        return None
    return request.client.host if request.client else None
