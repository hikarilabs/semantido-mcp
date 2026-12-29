# semantido-mcp

An MCP server for [semantido](https://github.com/hikarilabs/semantido) semantic layers. Agents
get your layer through tools: search it, describe a table, resolve a period, check SQL. Hosts get
the same content as resources. Give it a database and it also runs guarded, read-only SQL,
enforcing the privacy levels and default filters you wrote in the layer. Over HTTP it names each
caller and limits what they can use, and it can audit every call.

```
your semantido models ──► semantido-mcp ──MCP──► agents: tools       (LangGraph, Claude, ...)
  SQLAlchemy classes      lint gate              hosts: resources    (Claude Code @-mentions, ...)
  + annotations           caller checks
  + concept registry      SQL guard ──read-only──► database          (optional)
                          audit log
```

## What it reads, what it serves

- **It reads your models, and nothing else, for meaning.** At start-up it imports the module that
  builds your `SemanticLayer` and refuses to start if semantido's linter reports errors. The
  models carry the physical mapping (tables, columns, keys) and everything you wrote: meanings,
  synonyms, example values, application rules, privacy levels, default filters, joins with
  cardinality, concepts, time dimensions.
- **Agents pull context when they need it.** `search_schema` matches a question's words against
  names, synonyms, example values, concepts and descriptions; `describe_table` returns
  semantido's own Markdown for one table plus what the server enforces. There are no
  embeddings: past roughly 30 to 50 tables, put a retrieval step in front.
- **The agent writes the SQL; the server checks it and, with a database, runs it.** The model
  has the question and the context, and its reasoning stays visible. The server is where your
  annotations become rules: default filters are added, restricted columns are refused, and so is
  a sum that would double count across a one-to-many join.
- **The database is optional.** Without one the server is *context only*: it never connects,
  `check_query` returns the SQL to run, and you run it with your own database tool. With one,
  `run_query` and a start-up check that the database still matches the models switch on.

## Quick start

### Try the demo in Claude Code or Claude Desktop

The markets demo is in the repository, not in the PyPI package: four tables of trading data with
the traps agents fall into. Run it from a clone:

```bash
git clone https://github.com/hikarilabs/semantido-mcp.git
cd semantido-mcp
uv run python -m examples.markets.data ~/semantido-demo/markets.db
claude mcp add --transport stdio semantido-demo -- \
  uv run --directory "$PWD" semantido-mcp --models examples.markets \
  --database-url sqlite:////Users/you/semantido-demo/markets.db --today 2026-12-17
```

For Claude Desktop, add the same command to `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "semantido-demo": {
      "command": "uv",
      "args": [
        "run", "--directory", "/path/to/semantido-mcp", "semantido-mcp",
        "--models", "examples.markets",
        "--database-url", "sqlite:////Users/you/semantido-demo/markets.db",
        "--today", "2026-12-17"
      ]
    }
  }
}
```

An absolute SQLite path takes four slashes. `--today` freezes the calendar at the end of the demo
data; drop it for real data.

In Claude Code, `@semantido-demo:semantido://tables/trades` attaches a table's page, and
`/mcp__semantido-demo__answer_data_question` runs the prompt.

### Run it as a service

For agents that reach it over HTTP:

```bash
uv sync
cp .env.example .env     # the markets demo over HTTP on 127.0.0.1:8100, two dev clients, audit on
make demo                # builds data/markets.db and serves http://127.0.0.1:8100/mcp
make test
```

The example tokens file has two clients: `my-agent` may read the layer and run queries (token
`dev-semantido-token-change-me`), and `analyst-demo` may only read (token
`dev-analyst-token-change-me`). Clients send the token as `Authorization: Bearer <token>`;
`/health` answers without one. Every call lands in `data/audit.jsonl`. To point Claude Code at
the service as the read-only analyst, which sees every tool but `run_query`:
`claude mcp add --transport http semantido http://127.0.0.1:8100/mcp --header "Authorization: Bearer dev-analyst-token-change-me"`.

### Serve your own layer

Give the server a module that builds your layer:

```python
# myapp/semantic.py
from semantido import SemanticLayer

from myapp.concepts import REGISTRY
from myapp.models import Base


def build_layer() -> SemanticLayer:
    return Base.sync_semantic_layer(concept_registry=REGISTRY)
```

```bash
semantido-mcp check --models myapp.semantic --database-url postgresql://reader@db/markets
semantido-mcp --models myapp.semantic --database-url postgresql://reader@db/markets
```

`check` lints the layer and checks that the database has every table and column the layer
describes. It exits 1 when the server would refuse to start, so it can gate CI.

`--models` takes `module` or `module:attribute`. The attribute (`build_layer` if left out) can be
a function that returns a `SemanticLayer`, a `SemanticLayer`, or a semantido declarative base;
a base is synced without concepts, so use a function when you have a concept registry. The
server has to be able to import the module: run it in your project's environment
(`uv add semantido-mcp`, then `uv run semantido-mcp ...`), or with `--app-dir` pointing at your
project when the models need nothing beyond semantido and SQLAlchemy.

### Run it in Docker

`make docker` builds `semantido-mcp`, the server with no models in it. `make docker-demo` builds the
markets demo on top. The images listen on all interfaces, so they won't start without a way of
checking callers. The demo, with the example tokens, on this machine only:

```bash
make docker-demo
docker run --rm -p 127.0.0.1:8100:8100 \
  -v "$PWD/tokens.example.json:/run/tokens.json:ro" \
  -e SEMANTIDO_MCP_TOKENS_FILE=/run/tokens.json \
  semantido-mcp-demo
```

For your own layer, start from the server image, as
[`examples/markets/Dockerfile`](https://github.com/hikarilabs/semantido-mcp/blob/main/examples/markets/Dockerfile)
does:

```dockerfile
FROM semantido-mcp
USER root
COPY myapp ./myapp
# What your models or database need, such as a driver:
RUN uv pip install --python /app/.venv "psycopg[binary]"
USER app
ENV SEMANTIDO_MCP_MODELS=myapp.semantic
```

Pass `SEMANTIDO_MCP_DATABASE_URL` and your own tokens file when you run it, so no credentials end up
in the image. The audit log goes to stderr.

## How an agent answers a data question

1. `search_schema("client exposure")` maps business words to the schema through synonyms,
   concepts and example values: `counterparties`, `trades.notional`, ...
2. `describe_table("trades")` returns the table's columns and rules (such as "convert with
   fx_rates before adding up currencies"), its joins with cardinality, its time axis, the
   concepts involved, and what the server enforces.
3. `resolve_period("trades", "this month")` turns a relative period into exact dates and SQL
   filters on the table's time axis, with the period to compare it with.
4. `run_query(sql)` runs one SELECT through the guard, or `check_query(sql)` returns the SQL to
   run elsewhere. A refusal says what to fix.

The server sends these steps as its MCP instructions when a client connects, so an agent that
puts server instructions in its system prompt follows them.

## Tools

| Tool | What it returns |
|---|---|
| `list_tables` | Each table's meaning, concept, time axis and default filters |
| `search_schema` | Tables, columns and concepts matching business terms, best first |
| `describe_table` | Everything needed to query one table correctly |
| `resolve_period` | Exact dates, SQL filters and a comparison period for "this month", "last quarter", "2026-11", ... |
| `check_query` | Whether a SELECT is allowed; if so, the SQL to run (default filters added, row cap) and the filters applied; if not, why |
| `run_query` | Rows, row count, whether they were truncated, and the filters applied. Only when a database is set |

All tools are read-only and say so in their MCP annotations.

## Resources and the prompt

Resources carry the same content as the tools, for hosts that attach context themselves. A
model can't decide to read a resource: the host or the person does. That's why agents get tools,
and both are built on the same functions.

| Resource | Content |
|---|---|
| `semantido://layer` | The whole layer as Markdown (semantido's `to_markdown`) |
| `semantido://layer.json` | The whole layer as semantido JSON |
| `semantido://concepts` | The concept registry: definitions, synonyms, grain, relations |
| `semantido://ossie.yaml` | The layer as an Apache Ossie semantic model, named after the models module |
| `semantido://lint` | The lint report |
| `semantido://tables/<table>` | One table: the same text as `describe_table` |

The prompt `answer_data_question(question)` gives the same workflow as the instructions, followed
by the question.

## Who may call

Over HTTP the server checks a bearer token on every request and names the caller. There are
three ways to check, and any mix can be on at once:

| Setting | Callers | For |
|---|---|---|
| `SEMANTIDO_MCP_TOKENS_FILE` | One entry per client: its token's SHA-256 hash, its scopes, an optional expiry | Services and agents, one token each |
| `SEMANTIDO_MCP_JWT_*` | Users and apps of your identity provider, named by the token's subject | People, through single sign-on |
| `SEMANTIDO_MCP_TOKEN` | One shared token: every caller is `shared`, with every scope | Development |

Scopes decide what a caller can use, and a caller only sees what it can use:

| Scope | Default name | Covers |
|---|---|---|
| Read (`SEMANTIDO_MCP_READ_SCOPE`) | `semantido:read` | The discovery tools, `resolve_period`, `check_query`, the resources and the prompt |
| Query (`SEMANTIDO_MCP_QUERY_SCOPE`) | `semantido:query` | `run_query` |

Rename them to match what your identity provider issues, such as `Query.Run`.

Issue a token per client. It's printed once, and only its hash is stored:

```bash
semantido-mcp new-token my-agent --tokens-file tokens.json
semantido-mcp new-token analyst --scope semantido:read --expires 2027-06-30 --tokens-file tokens.json
```

Keep `tokens.json` out of git (this repository ignores it). `tokens.example.json` is only for the
local demo: its tokens are printed in this README, so never use it for a real deployment.

The server reads the tokens file at start-up, so restart it to add or revoke a client;
`semantido-mcp check` validates the file. With JWTs, `SEMANTIDO_MCP_JWT_AUDIENCE` is required: a
token issued for another service is refused, so tokens are never passed through. Over stdio
nothing is checked, because the client is the process that started the server.

## The audit log

Set `SEMANTIDO_MCP_AUDIT_LOG` (or `--audit-log`) to a file, or `-` for stderr, and every tool call,
resource read, prompt and refused token is recorded as one JSON line. This is `my-agent` running a
query, spread over several lines here:

```json
{"ts": "2026-12-18T22:41:28.943Z", "event": "tool", "name": "run_query", "outcome": "ok",
 "caller": "my-agent", "client_id": "my-agent", "scopes": ["semantido:query", "semantido:read"],
 "transport": "streamable-http", "client_ip": "127.0.0.1", "request_id": "2",
 "arguments": {"sql": "SELECT currency, SUM(notional) AS notional FROM trades GROUP BY currency"},
 "sql": "SELECT currency, SUM(notional) AS notional FROM (SELECT * FROM trades WHERE (status <> 'CANCELLED')) AS trades GROUP BY currency LIMIT 101",
 "tables": ["trades"], "applied_filters": {"trades": ["status <> 'CANCELLED'"]},
 "rows": 4, "truncated": false, "duration_ms": 6.1, "layer": "markets", "version": "0.1.0"}
```

- **Outcomes:** `ok`; `refused` when the guard turns SQL down (with the reason); `denied` when
  the caller lacks the scope, or a token is refused; `error` for anything else that failed.
- **`sql`** is what ran after the guard: default filters added, row cap applied.
- **Callers:** over HTTP, the client and its scopes; over stdio, `local:<user>`.
- **Never logged:** result rows (only how many), and tokens. A refused token is recorded by a
  12-character fingerprint of its hash. A request with no token at all gets a 401 before it
  reaches the server's checks, so it's in the HTTP access log, not the audit log.
- **Files** are reopened when they're moved, so logrotate works. The log never goes to stdout,
  which carries the protocol over stdio.

## Claude Code hooks

The server enforces the layer's rules on its own tools. A Claude Code session can still reach the
data other ways: a database client in Bash, or another MCP server's SQL tool. `semantido-mcp-hook`
carries the same rules to those, as Claude Code hooks:

| Hook | On | What it does |
|---|---|---|
| PreToolUse | `Bash` | Denies commands that go around the layer: a database client (`sqlite3`, `psql`, ...), driver code (`sqlite3.connect`, `create_engine`, ...), or the database file, tokens file or `.env` |
| PreToolUse | Other servers' SQL tools | Runs semantido's guard on the SQL. Refusals are denied with the reason; allowed SQL is rewritten with the default filters and row cap and shown to you to approve |
| PostToolUse | MCP tools | Redacts secrets in results before Claude sees them, and flags text that reads like instructions, so Claude treats it as data |

semantido-mcp's own tools get no decision: the server checks them. To turn the hooks on in a
project:

1. Install semantido-mcp in it: `uv add semantido-mcp`.
2. Copy the hooks and permissions from
   [`claude-code/settings.example.json`](https://github.com/hikarilabs/semantido-mcp/blob/main/claude-code/settings.example.json)
   into the project's `.claude/settings.json`.
3. Change `mcp__postgres__.*` to match your own SQL servers' tools.
4. Set `SEMANTIDO_MCP_MODELS` to the module that builds your layer, in the environment or the
   project's `.env`. Without a layer to check against, the hook denies other servers' SQL.

The hooks read the same `SEMANTIDO_MCP_*` settings as the server, and with
`SEMANTIDO_MCP_AUDIT_LOG` set they write their decisions to the same audit log
(`"event": "hook"`, caller `claude-code:<user>`).

- **No decision prints nothing.** The hooks never return `defer` for "no opinion": in a
  non-interactive run, `defer` ends the turn.
- **Rewritten SQL is shown to you** (`ask`). Set `SEMANTIDO_MCP_HOOK_DECISION=allow` to approve
  it without asking.
- **Bash patterns are a speed bump, not a wall.** A script file that opens the database gets
  past them. The wall is the `permissions.deny` rules in the same settings file, which keep
  Claude from reading the database and secrets, plus file permissions.
- **Fails closed.** SQL the hook can't check (no layer configured, say) is denied, and input
  it can't read exits 2, which blocks the call.

## What the guard enforces

| Rule | Why |
|---|---|
| One read-only SELECT; no DML, DDL, PRAGMA or ATTACH | SQLite files also open read-only (`mode=ro` and `PRAGMA query_only`) |
| Only tables the layer knows | Unknown names get the list of real tables back |
| No `CURRENT_DATE`, `date('now')` and the like | The database's today isn't the business calendar's; use `resolve_period` |
| No columns above `SEMANTIDO_MCP_MAX_PRIVACY_LEVEL` | semantido `privacy_level` becomes policy; `SELECT *` is refused where it would expose one |
| semantido `sql_filters` added to every reference to a table | Default filters can't be forgotten |
| No SUM/AVG/COUNT over one-side columns after a one-to-many join | The fan-out that double counts; checked per scope, so pre-aggregating in a CTE passes |
| A row cap, and a per-query timeout when it runs the query | Bounded cost per call |

Table and column names match without regard to case, as unquoted SQL identifiers do, so a
privacy rule on `Owner_Email` also stops `owner_email`. Currency conversion and other
application rules are guidance in `describe_table`, not checks.

## Periods and comparisons

"This month versus last month" hides three decisions: which day is today, how far the data
goes, and what a fair comparison is. `resolve_period` makes them in one place, on the table's
semantido time dimension:

- Today comes from `SEMANTIDO_MCP_BUSINESS_TIMEZONE`, or `SEMANTIDO_MCP_TODAY` for demos and
  tests, never from the database clock.
- With a database, a period that runs past the last day with data stops there and is marked
  incomplete, and it's compared with the same days of the previous one: 1-16 December against
  1-16 November, not the whole of November.
- Periods that start before the data does get a note with the business days missing.

Phrases: today, yesterday, this/last week, month, quarter or year, mtd/qtd/ytd, last N days,
`2026`, `2026-Q4`, `2026-11`, `November 2026`, `2026-11-03`, `2026-11-01..2026-11-15`.

## Settings

Every setting is an environment variable (also read from `.env`), and most have a flag. Flags
win.

| Variable | Flag | Default | What it does |
|---|---|---|---|
| `SEMANTIDO_MCP_MODELS` | `--models` | required | Module that builds the layer: `module` or `module:attribute` |
| `SEMANTIDO_MCP_APP_DIR` | `--app-dir` | `.` | Directory put on the import path first |
| `SEMANTIDO_MCP_DESCRIPTION` | `--description` | table names | What the data is, for the instructions |
| `SEMANTIDO_MCP_DATABASE_URL` | `--database-url` | unset: context only | SQLAlchemy URL to run queries on |
| `SEMANTIDO_MCP_DIALECT` | `--dialect` | generic SQL | Dialect `check_query` parses without a database |
| `SEMANTIDO_MCP_MAX_ROWS` | `--max-rows` | `200` | Row cap per query |
| `SEMANTIDO_MCP_QUERY_TIMEOUT_SECONDS` | `--query-timeout-seconds` | `5` | Per-query time limit |
| `SEMANTIDO_MCP_MAX_PRIVACY_LEVEL` | `--max-privacy-level` | `internal` | Highest privacy level that can be queried |
| `SEMANTIDO_MCP_BUSINESS_TIMEZONE` | `--business-timezone` | `UTC` | IANA timezone that decides today |
| `SEMANTIDO_MCP_TODAY` | `--today` | unset | Freeze today (demos, tests) |
| `SEMANTIDO_MCP_TRANSPORT` | `--transport` | `stdio` | `stdio` or `http` |
| `SEMANTIDO_MCP_HOST`, `_PORT`, `_PATH` | `--host`, `--port`, `--path` | `127.0.0.1`, `8100`, `/mcp` | Where HTTP listens |
| `SEMANTIDO_MCP_STATELESS` | | `true` | Stateless HTTP, so it can sit behind a load balancer |
| `SEMANTIDO_MCP_LOG_LEVEL` | `--log-level` | `INFO` | Logs go to stderr |
| `SEMANTIDO_MCP_TOKENS_FILE` | `--tokens-file` | unset | Per-client tokens, stored hashed, with scopes |
| `SEMANTIDO_MCP_JWT_JWKS_URI` or `SEMANTIDO_MCP_JWT_PUBLIC_KEY` | environment only | unset | Where JWT signatures are checked: a JWKS URL, or a PEM key (text or file) |
| `SEMANTIDO_MCP_JWT_AUDIENCE` | environment only | required with JWTs | This server's audience; JWTs for anything else are refused |
| `SEMANTIDO_MCP_JWT_ISSUER`, `_JWT_ALGORITHM` | environment only | unset | The issuer and signing algorithm a JWT must have |
| `SEMANTIDO_MCP_TOKEN` | environment only | unset | One shared token, with every scope (development) |
| `SEMANTIDO_MCP_READ_SCOPE`, `_QUERY_SCOPE` | environment only | `semantido:read`, `semantido:query` | Scope names |
| `SEMANTIDO_MCP_AUDIT_LOG` | `--audit-log` | unset | Audit log: a file of JSON lines, or `-` for stderr |
| `SEMANTIDO_MCP_HOOK_DECISION` | environment only | `ask` | What the hook does with SQL it has rewritten: `ask` or `allow` |
| `SEMANTIDO_MCP_HOOK_GUARDED_SERVERS` | environment only | `semantido*` | MCP servers that check their own SQL, which the hook leaves alone |

HTTP on anything but a loopback address needs at least one way of checking callers.

## The markets demo

In a clone, `make demo-db` builds a deterministic SQLite database (fixed seed): about 160 trades
with 8 counterparties from 2026-11-02 to 2026-12-16, two legs per interest rate swap, daily FX
rates, and a few cancelled trades. It has the classic traps:

| Mistake | Wrong answer | Right answer | Handled by |
|---|---|---|---|
| Counting cancelled trades | 160 trades | 153 | enforced default filter |
| Summing trade notional after joining swap legs | 936m | 468m | guard refuses the query |
| Adding notionals across currencies | 2.40bn | 1.94bn USD | application rule in `describe_table` |
| Comparing December so far with all of November | -47.2% | -9.0% (1-16 Dec vs 1-16 Nov) | `resolve_period` |

Its models (`examples/markets/`) are a template for your own.

## Databases

- **SQLite** is what the tests run on. Files open read-only, and a progress handler stops
  queries that run past the timeout, since SQLite has no statement timeout. It also has no date
  or fixed-point types, so `describe_table` tells agents to bucket months with `strftime`.
- **Other databases** (Postgres, Snowflake, ...): set the URL, install the driver, and connect as
  a role that can only SELECT, with a statement timeout set on the role. The guard parses with
  the engine's dialect and is the second line of defence, not the first.
- The start-up check compares the layer with the database's default schema.

## Layout

| Path | What lives there |
|---|---|
| `server.py` | `build_server()`: tools, resources, prompt, instructions, `/health` |
| `catalog.py` | Read side of the layer: listing, search, per-table Markdown, whole-layer documents |
| `guard.py` | The SQL guard (sqlglot) |
| `periods.py` | Period phrases to exact dates, like-for-like comparisons, SQL filters |
| `database.py` | Read-only engine, timed fetch, schema-drift check |
| `loader.py` | `--models` to a `SemanticLayer` |
| `auth.py` | Who may call: tokens file, JWTs, the shared token; issuing tokens |
| `audit.py`, `middleware.py` | The audit log, and the server middleware that writes to it |
| `hooks.py` | `semantido-mcp-hook`: the Claude Code hooks |
| `cli.py` | `semantido-mcp serve`, `check` and `new-token` |
| `settings.py`, `errors.py` | `SEMANTIDO_MCP_*` settings, start-up errors |
| `examples/markets/` | The demo: models, concept registry, data |

## Development

```bash
uv sync
make test      # in memory, over HTTP and over stdio; no keys or servers needed
make lint
make build     # hatch build: wheel and sdist in dist/, checked with twine
make publish   # build, then hatch publish to PyPI
```

Requires Python 3.11 or later, and `semantido>=0.7,<0.8`. Licensed under Apache 2.0.
