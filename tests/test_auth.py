"""Who may call over HTTP: tokens files, JWTs, scopes, and what each caller can see."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.server.auth.providers.jwt import RSAKeyPair

from semantido_mcp.access.auth import (
    Callers,
    SharedTokenVerifier,
    TokenFileVerifier,
    fingerprint,
    hash_token,
    read_tokens_file,
    write_tokens_file,
)
from semantido_mcp.access.auth import Client as TokenClient
from semantido_mcp.errors import StartupError
from semantido_mcp.settings import QUERY_SCOPE, READ_SCOPE, Settings
from tests.conftest import MODELS, TODAY
from tests.helpers import audit_records, log_text, serving
from tests.test_tools import TOOLS

ANALYST, AGENT, RETIRED = "analyst-token-0001", "agent-token-0002", "retired-token-0003"
ISSUER, AUDIENCE = "https://idp.example.org", "semantido-mcp"


@pytest.fixture
def tokens_file(tmp_path: Path) -> Path:
    path = tmp_path / "tokens.json"
    write_tokens_file(
        path,
        [
            TokenClient("analyst", hash_token(ANALYST), (READ_SCOPE,)),
            TokenClient("my-agent", hash_token(AGENT), (READ_SCOPE, QUERY_SCOPE)),
            TokenClient(
                "old-agent",
                hash_token(RETIRED),
                (READ_SCOPE, QUERY_SCOPE),
                expires=datetime(2026, 1, 1, tzinfo=UTC),
            ),
        ],
    )
    return path


def http_settings(demo_db: Path, **overrides: object) -> Settings:
    return Settings(
        _env_file=None,
        models=MODELS,
        transport="http",
        database_url=f"sqlite:///{demo_db}",
        today=TODAY,
        **overrides,
    )


# Over HTTP ------------------------------------------------------------------------------------


async def test_each_caller_sees_and_uses_only_what_its_scopes_allow(
    demo_db: Path, tokens_file: Path, tmp_path: Path
) -> None:
    audit = tmp_path / "audit.jsonl"
    settings = http_settings(demo_db, tokens_file=str(tokens_file), audit_log=str(audit))
    async with serving(settings) as url:
        async with Client(f"{url}/mcp", auth=ANALYST) as client:
            analyst_tools = {tool.name for tool in await client.list_tools()}
            refused = await client.call_tool("run_query", {"sql": "SELECT 1"}, raise_on_error=False)
            described = await client.call_tool("describe_table", {"table": "trades"})
            pages = {str(resource.uri) for resource in await client.list_resources()}
        async with Client(f"{url}/mcp", auth=AGENT) as client:
            agent_tools = {tool.name for tool in await client.list_tools()}
            counted = await client.call_tool("run_query", {"sql": "SELECT COUNT(*) FROM trades"})
        with pytest.raises(Exception, match=r"error response|401|nauthorized"):
            async with Client(f"{url}/mcp", auth=RETIRED) as client:  # expired
                await client.list_tools()

    assert analyst_tools == TOOLS - {"run_query"}  # can read the layer, can't run queries
    assert refused.is_error
    assert "Enforced by semantido-mcp" in described.content[0].text
    assert "semantido://layer" in pages
    assert agent_tools == TOOLS
    assert counted.structured_content["rows"] == [[153]]

    records = audit_records(audit)
    by_call = {(r.get("caller"), r.get("name")): r for r in records if r["event"] == "tool"}
    denied = by_call[("analyst", "run_query")]
    assert (denied["outcome"], denied["reason"], denied["scopes"]) == (
        "denied",
        "missing scope",
        [READ_SCOPE],
    )
    assert (denied["transport"], denied["client_ip"]) == ("streamable-http", "127.0.0.1")
    assert by_call[("analyst", "describe_table")]["outcome"] == "ok"
    ran = by_call[("my-agent", "run_query")]
    assert (ran["outcome"], ran["rows"], ran["tables"]) == ("ok", 1, ["trades"])
    assert "status <> 'CANCELLED'" in ran["sql"]
    refusals = [r for r in records if r["event"] == "auth"]  # one per attempt the client made
    assert refusals
    assert {r["token_fingerprint"] for r in refusals} == {fingerprint(RETIRED)}
    assert not any(token in log_text(audit) for token in (ANALYST, AGENT, RETIRED))


async def test_jwts_must_be_issued_for_this_server(demo_db: Path, tmp_path: Path) -> None:
    keys = RSAKeyPair.generate()
    key_file = tmp_path / "idp-public.pem"
    key_file.write_text(keys.public_key)
    settings = http_settings(
        demo_db, jwt_public_key=str(key_file), jwt_issuer=ISSUER, jwt_audience=AUDIENCE
    )
    reader = keys.create_token(
        subject="dragos", issuer=ISSUER, audience=AUDIENCE, scopes=[READ_SCOPE]
    )
    for_another_service = keys.create_token(
        subject="dragos", issuer=ISSUER, audience="payments-api", scopes=[READ_SCOPE, QUERY_SCOPE]
    )
    async with serving(settings) as url:
        async with Client(f"{url}/mcp", auth=reader) as client:
            tools = {tool.name for tool in await client.list_tools()}
        with pytest.raises(Exception, match=r"error response|401|nauthorized"):
            async with Client(f"{url}/mcp", auth=for_another_service) as client:
                await client.list_tools()
    assert tools == TOOLS - {"run_query"}


async def test_custom_scope_names_for_your_identity_provider(demo_db: Path, tmp_path: Path) -> None:
    keys = RSAKeyPair.generate()
    settings = http_settings(
        demo_db,
        jwt_public_key=keys.public_key,  # the PEM text itself works too
        jwt_audience=AUDIENCE,
        read_scope="Layer.Read",
        query_scope="Query.Run",
    )
    token = keys.create_token(audience=AUDIENCE, scopes=["Layer.Read", "Query.Run"])
    async with serving(settings) as url, Client(f"{url}/mcp", auth=token) as client:
        tools = {tool.name for tool in await client.list_tools()}
    assert tools == TOOLS


# The pieces -----------------------------------------------------------------------------------


async def test_tokens_file_checks_hash_and_expiry(tokens_file: Path) -> None:
    verifier = TokenFileVerifier(read_tokens_file(tokens_file))
    accepted = await verifier.verify_token(AGENT)
    assert (accepted.client_id, accepted.scopes) == ("my-agent", [READ_SCOPE, QUERY_SCOPE])
    assert await verifier.verify_token(RETIRED) is None  # expired
    assert await verifier.verify_token("guess") is None


async def test_callers_try_each_check_and_report_what_none_accepted() -> None:
    refused: list[str] = []
    callers = Callers(
        [
            TokenFileVerifier([TokenClient("a", hash_token("token-a"), (READ_SCOPE,))]),
            SharedTokenVerifier("shared-token", [READ_SCOPE, QUERY_SCOPE]),
        ],
        on_refused=refused.append,
    )
    assert (await callers.verify_token("token-a")).client_id == "a"
    assert (await callers.verify_token("shared-token")).client_id == "shared"
    assert await callers.verify_token("nope") is None
    assert refused == ["nope"]


def test_tokens_file_is_written_owner_only_and_reads_back(tmp_path: Path) -> None:
    path = tmp_path / "tokens.json"
    client = TokenClient(
        "my-agent", hash_token(AGENT), (READ_SCOPE,), datetime(2027, 6, 30, tzinfo=UTC)
    )
    write_tokens_file(path, [client])
    assert path.stat().st_mode & 0o777 == 0o600
    assert read_tokens_file(path) == [client]
    assert json.loads(path.read_text())["clients"][0]["expires"] == "2027-06-30T00:00:00+00:00"


GOOD = {"client_id": "a", "token_sha256": "0" * 64, "scopes": [READ_SCOPE]}


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("not json", "isn't valid JSON"),
        ("[]", 'needs a "clients" list'),
        (json.dumps({"clients": [{**GOOD, "client_id": ""}]}), "client_id is required"),
        (json.dumps({"clients": [{**GOOD, "token_sha256": "abc"}]}), "64 lowercase hex"),
        (json.dumps({"clients": [{**GOOD, "scopes": "semantido:read"}]}), "list of strings"),
        (json.dumps({"clients": [{**GOOD, "scope": ["x"]}]}), "unknown field"),
        (json.dumps({"clients": [{**GOOD, "expires": "soon"}]}), "expires must be"),
        (json.dumps({"clients": [GOOD, {**GOOD, "token_sha256": "1" * 64}]}), "client_id twice"),
        (json.dumps({"clients": [GOOD, {**GOOD, "client_id": "b"}]}), "the same token twice"),
    ],
)
def test_explains_a_bad_tokens_file(tmp_path: Path, content: str, message: str) -> None:
    path = tmp_path / "tokens.json"
    path.write_text(content)
    with pytest.raises(StartupError, match=message):
        read_tokens_file(path)


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ({"jwt_jwks_uri": "https://idp/jwks"}, "JWT_AUDIENCE must be set"),
        (
            {"jwt_jwks_uri": "https://idp/jwks", "jwt_public_key": "k", "jwt_audience": "a"},
            "not both",
        ),
        ({"jwt_audience": "semantido-mcp"}, "need SEMANTIDO_MCP_JWT_JWKS_URI"),
    ],
)
def test_jwt_settings_need_keys_and_an_audience(settings: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Settings(_env_file=None, **settings)


def test_stdio_drops_every_way_of_checking_callers() -> None:
    settings = Settings(
        _env_file=None, token="t", tokens_file="f.json", jwt_jwks_uri="https://i", jwt_audience="a"
    )
    assert settings.uses_auth
    assert not settings.without_auth().uses_auth
