"""Who is calling over HTTP: bearer tokens, checked three ways, each caller named for the audit.

- **Tokens file:** one entry per client, with the token stored only as its SHA-256 hash, the
  client's scopes and an optional expiry. Issue tokens with `semantido-mcp new-token`. Edits
  apply on restart.
- **JWTs** from your identity provider, checked against its keys (JWKS URL or a public key), its
  issuer, and this server's audience. A token issued for another service is refused, so tokens
  are never passed through from elsewhere.
- **One shared token** (SEMANTIDO_MCP_TOKEN): every caller is "shared", with every scope. For
  development and single-client setups.

Any mix can be on at once; a token is accepted by the first that recognises it. Scopes decide
what a caller may use: the read scope covers the layer (discovery tools, check_query, resources,
the prompt) and the query scope covers run_query. Over stdio there are no callers to check: the
client is the process that started the server.
"""

import hashlib
import hmac
import json
import re
import secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any

from fastmcp.server.auth import AccessToken, TokenVerifier
from fastmcp.server.auth.providers.jwt import JWTVerifier

from semantido_mcp.access.audit import fingerprint as fingerprint  # tokens are named in logs by it
from semantido_mcp.errors import StartupError
from semantido_mcp.settings import Settings

_SHA256 = re.compile(r"[0-9a-f]{64}")
_CLIENT_FIELDS = {"client_id", "token_sha256", "scopes", "expires"}


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(32)


# Tokens file ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Client:
    client_id: str
    token_sha256: str
    scopes: tuple[str, ...]
    expires: datetime | None = None

    def entry(self) -> dict[str, Any]:
        """This client as it's written in the tokens file."""
        entry: dict[str, Any] = {
            "client_id": self.client_id,
            "token_sha256": self.token_sha256,
            "scopes": list(self.scopes),
        }
        if self.expires:
            entry["expires"] = self.expires.isoformat()
        return entry


def parse_expiry(value: str) -> datetime:
    """An expiry from the tokens file: a date (the token stops working at the start of that day,
    UTC) or a date and time (UTC unless it says otherwise)."""
    try:
        if len(value) == 10:
            return datetime.combine(date.fromisoformat(value), time.min, tzinfo=UTC)
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(
            f"expires must be YYYY-MM-DD or an ISO date and time, not {value!r}"
        ) from exc
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def read_tokens_file(path: str | Path) -> list[Client]:
    """The clients in a tokens file: {"clients": [{"client_id", "token_sha256", "scopes",
    "expires"?}, ...]}. Raises StartupError saying what's wrong with the file."""
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise StartupError(f"tokens file {path} doesn't exist") from exc
    except json.JSONDecodeError as exc:
        raise StartupError(f"tokens file {path} isn't valid JSON: {exc}") from exc
    entries = data.get("clients") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise StartupError(f'tokens file {path} needs a "clients" list')

    clients: list[Client] = []
    for number, entry in enumerate(entries, start=1):
        where = f"tokens file {path}, client {number}"
        if not isinstance(entry, dict):
            raise StartupError(f"{where}: each client is an object")
        if unknown := set(entry) - _CLIENT_FIELDS:
            raise StartupError(f"{where}: unknown field(s) {', '.join(sorted(unknown))}")
        client_id, digest, scopes = (
            entry.get(key) for key in ("client_id", "token_sha256", "scopes")
        )
        if not isinstance(client_id, str) or not client_id.strip():
            raise StartupError(f"{where}: client_id is required")
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
            raise StartupError(
                f"{where} ({client_id}): token_sha256 must be 64 lowercase hex digits"
            )
        if not isinstance(scopes, list) or not all(isinstance(s, str) and s for s in scopes):
            raise StartupError(f"{where} ({client_id}): scopes must be a list of strings")
        try:
            expires = parse_expiry(entry["expires"]) if entry.get("expires") else None
        except ValueError as exc:
            raise StartupError(f"{where} ({client_id}): {exc}") from exc
        clients.append(Client(client_id, digest, tuple(scopes), expires))

    for attribute, label in (("client_id", "client_id"), ("token_sha256", "token")):
        values = [getattr(client, attribute) for client in clients]
        if duplicates := sorted({value for value in values if values.count(value) > 1}):
            shown = duplicates if attribute == "client_id" else [d[:12] for d in duplicates]
            raise StartupError(f"tokens file {path}: the same {label} twice: {', '.join(shown)}")
    return clients


def write_tokens_file(path: str | Path, clients: Sequence[Client]) -> None:
    """Rewrite the tokens file in one step, readable only by its owner."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    draft = path.with_name(f".{path.name}.tmp")
    body = json.dumps({"clients": [client.entry() for client in clients]}, indent=2) + "\n"
    draft.write_text(body, encoding="utf-8")
    draft.chmod(0o600)
    draft.replace(path)


class TokenFileVerifier(TokenVerifier):
    """Accepts the tokens in a tokens file, by hash, until they expire."""

    def __init__(self, clients: Sequence[Client]) -> None:
        super().__init__()
        self._clients = {client.token_sha256: client for client in clients}

    async def verify_token(self, token: str) -> AccessToken | None:
        client = self._clients.get(hash_token(token))
        if client is None or (client.expires and datetime.now(UTC) >= client.expires):
            return None
        return AccessToken(
            token=token,
            client_id=client.client_id,
            subject=client.client_id,
            scopes=list(client.scopes),
            expires_at=int(client.expires.timestamp()) if client.expires else None,
        )


class SharedTokenVerifier(TokenVerifier):
    """One pre-shared token, compared in constant time; its holder gets every scope."""

    def __init__(self, token: str, scopes: Sequence[str]) -> None:
        super().__init__()
        self._token = token.encode()
        self._scopes = list(scopes)

    async def verify_token(self, token: str) -> AccessToken | None:
        if hmac.compare_digest(token.encode(), self._token):
            return AccessToken(
                token=token, client_id="shared", subject="shared", scopes=self._scopes
            )
        return None


class Callers(TokenVerifier):
    """Tries each way of checking tokens in turn, and reports the tokens none accepted."""

    def __init__(
        self,
        verifiers: Sequence[TokenVerifier],
        *,
        on_refused: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__()
        self._verifiers = list(verifiers)
        self._on_refused = on_refused

    async def verify_token(self, token: str) -> AccessToken | None:
        for verifier in self._verifiers:
            if (accepted := await verifier.verify_token(token)) is not None:
                return accepted
        if self._on_refused:
            self._on_refused(token)
        return None


def build_auth(
    settings: Settings, *, on_refused: Callable[[str], None] | None = None
) -> Callers | None:
    """The token checks the settings ask for, or None when callers aren't checked."""
    verifiers: list[TokenVerifier] = []
    if settings.tokens_file:
        verifiers.append(TokenFileVerifier(read_tokens_file(settings.tokens_file)))
    if settings.uses_jwt:
        verifiers.append(
            JWTVerifier(
                jwks_uri=settings.jwt_jwks_uri,
                public_key=_pem(settings.jwt_public_key),
                issuer=settings.jwt_issuer,
                audience=settings.jwt_audience,
                algorithm=settings.jwt_algorithm,
            )
        )
    if settings.token:
        verifiers.append(
            SharedTokenVerifier(
                settings.token.get_secret_value(), [settings.read_scope, settings.query_scope]
            )
        )
    return Callers(verifiers, on_refused=on_refused) if verifiers else None


def _pem(value: str | None) -> str | None:
    """A PEM key given as text, or read from the file it names."""
    if value is None or value.lstrip().startswith("-----BEGIN"):
        return value
    try:
        return Path(value).read_text(encoding="utf-8")
    except OSError as exc:
        raise StartupError(f"can't read the JWT public key file {value}: {exc}") from exc
