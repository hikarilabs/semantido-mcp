"""Settings: environment variables, blanks, and what has to be set."""

from datetime import date

import pytest

from semantido_mcp.errors import StartupError
from semantido_mcp.settings import Settings


def test_blank_environment_values_mean_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("MODELS", "DATABASE_URL", "DIALECT", "TOKEN", "TODAY", "DESCRIPTION"):
        monkeypatch.setenv(f"SEMANTIDO_MCP_{name}", "")
    settings = Settings(_env_file=None)
    assert settings.models is None
    assert settings.database_url is None
    assert settings.token is None
    assert settings.today is None


def test_reads_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SEMANTIDO_MCP_MODELS", "myapp.semantic:build_layer")
    monkeypatch.setenv("SEMANTIDO_MCP_MAX_PRIVACY_LEVEL", "confidential")
    monkeypatch.setenv("SEMANTIDO_MCP_TODAY", "2026-12-17")
    settings = Settings(_env_file=None)
    assert settings.require_models() == "myapp.semantic:build_layer"
    assert settings.max_privacy_level == "CONFIDENTIAL"
    assert settings.current_date() == date(2026, 12, 17)


def test_models_must_be_set_to_serve() -> None:
    with pytest.raises(StartupError, match=r"--models examples\.markets"):
        Settings(_env_file=None).require_models()


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("business_timezone", "Mars/Olympus_Mons", "unknown timezone"),
        ("max_privacy_level", "top-secret", "PUBLIC"),
        ("transport", "carrier-pigeon", "stdio"),
    ],
)
def test_rejects_bad_values(field: str, value: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Settings(_env_file=None, **{field: value})
