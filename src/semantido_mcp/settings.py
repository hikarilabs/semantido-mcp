"""Settings from SEMANTIDO_MCP_* environment variables or `.env`; flags override both."""

import ipaddress
from datetime import date, datetime
from functools import lru_cache
from typing import Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from semantido_mcp.errors import StartupError

PrivacyName = Literal["PUBLIC", "INTERNAL", "RESTRICTED", "CONFIDENTIAL"]
READ_SCOPE = "semantido:read"
QUERY_SCOPE = "semantido:query"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SEMANTIDO_MCP_", env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # The semantic layer ----------------------------------------------------------------------
    models: str | None = None
    """Where the layer comes from: `module` or `module:attribute`. The attribute (`build_layer`
    if left out) is a function returning a SemanticLayer, a SemanticLayer, or a semantido
    declarative base."""
    app_dir: str = "."
    """Directory put on the import path before importing `models` (like uvicorn's --app-dir)."""
    description: str | None = None
    """What the data is, in a few words ("the firm's trading data"), for the instructions."""

    # Queries: all optional --------------------------------------------------------------------
    database_url: str | None = None
    """SQLAlchemy URL. Unset means context only: no run_query, and nothing connects to a
    database. SQLite files open read-only; for other databases connect as a read-only role."""
    dialect: str | None = None
    """SQL dialect check_query parses with when no database is set (sqlite, postgres, ...).
    With a database, the engine's dialect is used."""
    max_rows: int = 200
    """Hard cap on rows one query returns (callers may ask for fewer)."""
    query_timeout_seconds: float = 5.0
    max_privacy_level: PrivacyName = "INTERNAL"
    """Columns annotated above this level can't be queried through the server."""

    # Time -----------------------------------------------------------------------------------
    business_timezone: str = "UTC"
    """IANA timezone whose calendar decides which day "today" is for relative periods."""
    today: date | None = None
    """Freeze "today" (YYYY-MM-DD) for demos and tests. Leave unset in production."""

    # Transport ------------------------------------------------------------------------------
    transport: Literal["stdio", "http"] = "stdio"
    """stdio for desktop clients (Claude Desktop, Claude Code); http for services."""
    host: str = "127.0.0.1"
    port: int = 8100
    path: str = "/mcp"
    stateless: bool = True
    log_level: str = "INFO"

    # Who may call over HTTP: any mix of the three; one is required off loopback ----------------
    tokens_file: str | None = None
    """JSON file of per-client tokens, stored as SHA-256 hashes, each with its scopes."""
    jwt_jwks_uri: str | None = None
    """JWKS URL of the identity provider whose JWTs are accepted."""
    jwt_public_key: str | None = None
    """Or a PEM public key (the text, or a path to it) to check JWT signatures with."""
    jwt_issuer: str | None = None
    jwt_audience: str | None = None
    """This server's audience: JWTs issued for anything else are refused. Required with JWTs."""
    jwt_algorithm: str | None = None
    token: SecretStr | None = None
    """One shared token: every caller is "shared", with every scope. For development."""
    read_scope: str = READ_SCOPE
    """Scope a caller needs for the layer: discovery tools, check_query, resources, prompt."""
    query_scope: str = QUERY_SCOPE
    """Scope a caller needs for run_query."""

    # Claude Code hooks (semantido-mcp-hook) --------------------------------------------------
    hook_decision: Literal["ask", "allow"] = "ask"
    """For SQL the hook passes on another server's tool: show the rewritten SQL to the user to
    approve ("ask"), or approve it ("allow")."""
    hook_guarded_servers: str = "semantido*"
    """MCP servers whose SQL is checked by the server itself (semantido-mcp), comma-separated
    shell-style patterns: the hook leaves their calls alone."""

    # Audit ----------------------------------------------------------------------------------
    audit_log: str | None = None
    """Audit log destination: a file path (JSON lines), or "-" for stderr. Unset: no audit."""

    @field_validator(
        "models",
        "description",
        "database_url",
        "dialect",
        "token",
        "today",
        "tokens_file",
        "jwt_jwks_uri",
        "jwt_public_key",
        "jwt_issuer",
        "jwt_audience",
        "jwt_algorithm",
        "audit_log",
        mode="before",
    )
    @classmethod
    def _blank_means_none(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("max_privacy_level", mode="before")
    @classmethod
    def _privacy_in_any_case(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @field_validator("business_timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone {value!r}; use an IANA name") from exc
        return value

    @model_validator(mode="after")
    def _check_auth(self) -> Self:
        if self.jwt_jwks_uri and self.jwt_public_key:
            raise ValueError(
                "set SEMANTIDO_MCP_JWT_JWKS_URI or SEMANTIDO_MCP_JWT_PUBLIC_KEY, not both"
            )
        if self.uses_jwt and not self.jwt_audience:
            raise ValueError(
                "SEMANTIDO_MCP_JWT_AUDIENCE must be set with JWTs, so tokens issued for other "
                "services are refused"
            )
        if (self.jwt_audience or self.jwt_issuer) and not self.uses_jwt:
            raise ValueError(
                "JWT settings need SEMANTIDO_MCP_JWT_JWKS_URI or SEMANTIDO_MCP_JWT_PUBLIC_KEY"
            )
        if self.transport == "http" and not self.uses_auth and not is_loopback(self.host):
            raise ValueError(
                f"to serve HTTP on {self.host!r}, set SEMANTIDO_MCP_TOKENS_FILE, JWT settings or "
                "SEMANTIDO_MCP_TOKEN; only loopback hosts may run without auth"
            )
        return self

    @property
    def uses_jwt(self) -> bool:
        return bool(self.jwt_jwks_uri or self.jwt_public_key)

    @property
    def uses_auth(self) -> bool:
        return bool(self.token or self.tokens_file or self.uses_jwt)

    def without_auth(self) -> "Settings":
        """These settings with every way of checking callers turned off (for stdio)."""
        cleared = (
            "token",
            "tokens_file",
            "jwt_jwks_uri",
            "jwt_public_key",
            "jwt_issuer",
            "jwt_audience",
            "jwt_algorithm",
        )
        return self.model_copy(update=dict.fromkeys(cleared))

    def current_date(self) -> date:
        """Today in the business timezone, unless a date is frozen."""
        return self.today or datetime.now(ZoneInfo(self.business_timezone)).date()

    def require_models(self) -> str:
        if not self.models:
            raise StartupError(
                "Set SEMANTIDO_MCP_MODELS (or --models) to the module that builds your layer, "
                "e.g. myapp.semantic or myapp.semantic:build_layer. "
                "To try the demo, in a clone of semantido-mcp: --models examples.markets"
            )
        return self.models


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@lru_cache
def get_settings() -> Settings:
    return Settings()
