"""Process-level settings from environment variables or `.env`.

Anything that varies per run (which model, which user, step budget) belongs in `context.py`.
"""

from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class MCPServer(BaseModel):
    """One external MCP server the executor takes tools from."""

    url: str
    token: SecretStr | None = None
    """Sent as `Authorization: Bearer <token>`."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    log_level: str = "INFO"
    llm_timeout_seconds: float = 60.0
    llm_max_retries: int = 2

    mcp_servers: dict[str, MCPServer] = Field(default_factory=dict)
    """Read from MCP_SERVERS as JSON, e.g.
    {"semantido": {"url": "http://127.0.0.1:8100/mcp", "token": "..."}}.
    With more than one server, tool names get the server name as a prefix
    (semantido_run_query)."""

    mcp_timeout_seconds: float = 30.0
    mcp_tools_ttl_seconds: float = 300.0
    """How long a server's tool list is reused before it is fetched again."""

    mcp_tool_pinning: Literal["enforce", "warn", "off"] = "enforce"
    """What happens to tool definitions or server instructions that differ from the approved
    ones in MCP_TOOLS_LOCK: enforce leaves them out, warn uses them and logs, off doesn't check.
    See tools/pinning.py."""

    clock_today: date | None = None
    """Freezes the date the clock tools report (CLOCK_TODAY), for demos whose data stops on a fixed
    day; semantido-mcp's demo freezes 2026-12-17. Leave it empty for real use."""

    @field_validator("clock_today", mode="before")
    @classmethod
    def _empty_means_unset(cls, value: object) -> object:
        return None if value == "" else value

    mcp_tools_lock: Path = Path("mcp.lock.json")
    """The approved definitions. A relative path is read from the working directory, like .env."""


@lru_cache
def get_settings() -> Settings:
    return Settings()
