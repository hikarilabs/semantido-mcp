# semantic-agent

A plan → act → respond agent on LangGraph 1.x, laid out for production. `graph.py` only wires the
graph; nodes, routing, prompts and models each live in their own module, and every unit test runs
the real graph offline against scripted models.

The semantic layer lives in its own FastMCP service, semantido-mcp, which the agent reaches as
an MCP client over streamable HTTP. Three small helpers run in-process: a calculator and two
clock tools. The Agent Server's own MCP endpoint is switched off (`"disable_mcp": true` in
`langgraph.json`).

```
semantic-agent (LangGraph, MCP client) --HTTP + token-->  semantido-mcp  (semantic layer + SQLite)
  local tools: calculator, current_time, days_between
```

semantido-mcp has its own Python environment, so semantido, SQLAlchemy and database drivers never
share pins with LangGraph, and the database credentials stay with the server.

## Quick start

```bash
# terminal 1: the semantic layer, semantido-mcp, over the demo SQLite database
cd ../.. && uv sync && cp .env.example .env && make demo

# terminal 2: the agent
uv sync                  # Python 3.12 env including dev tools
cp .env.example .env     # add ANTHROPIC_API_KEY; MCP_SERVERS already points at semantido-mcp
make check-tools         # semantido-mcp's demo tools are approved in mcp.lock.json already
make dev                 # langgraph dev: local Agent Server + Studio on http://127.0.0.1:2024
make chat                # or chat in the terminal (/remember <fact> saves a memory)
make test                # offline unit tests, no keys and no servers needed
```

Then ask a data question, such as "Who were our three biggest clients by notional in
November?". The planner makes it one step; the executor searches the semantic layer, describes
the tables it needs and runs a query, and semantido-mcp refuses SQL that would double count.
For "How is our USD notional this month compared with last month?", semantido-mcp's
`resolve_period` supplies like-for-like dates (1-16 December against 1-16 November, since the
demo data stops on the 16th), and the comparison runs as one query: -9.0%, not the -47.2% you
get against the whole of November.

## The semantic layer: semantido-mcp

Data questions go through [semantido-mcp](https://github.com/hikarilabs/semantido-mcp), the
MCP server for semantido semantic layers.

- The executor calls its tools: `search_schema`, `describe_table`, `resolve_period` and
  `run_query`, plus `list_tables` and `check_query`. Its usage instructions go into the
  executor's system prompt.
- It also publishes the layer as MCP resources (`semantido://layer`,
  `semantido://tables/<table>`, ...) for hosts like Claude Code. This agent doesn't read them:
  a model can only pull context through tools.
- The quick start serves its markets example (`examples.markets`) over the demo
  SQLite database, and `mcp.lock.json` already approves what that demo serves. For your own
  data, set semantido-mcp's `SEMANTIDO_MCP_MODELS` to the module that builds your layer and
  `SEMANTIDO_MCP_DATABASE_URL` to your database, then approve its tools again: its
  instructions describe the layer it serves. The agent's code doesn't change.

## How a turn runs

```
START -> plan -> act -> plan -> ...      while the planner returns steps
         plan -> respond -> END          once it returns none, or max_steps have run
```

- **plan** asks the main model for the remaining steps (structured output into `schemas.Plan`),
  showing it the tools the MCP servers currently offer. Once `max_steps` steps have run this turn
  it stops asking and hands over to `respond`.
- **act** runs the next step through a `create_agent` tool loop (`agents/executor.py`) guarded by
  call-limit middleware. The executor gets one focused task and returns one result; its tool-call
  chatter stays out of the conversation.
- **respond** writes the reply from the conversation, this turn's step results and the user's
  long-term memories, then clears the scratchpad so the next turn on the thread starts clean.

## Layout

| Path | What lives there |
|---|---|
| `langgraph.json` | Graph registry for `langgraph dev`, Studio and Agent Server |
| `mcp.lock.json` | The MCP tool definitions and server instructions approved for the prompt |
| `src/semantic_agent/graph.py` | Composition root: `build_graph()` and the exported `graph` |
| `state.py` | `State`, plus the narrow `InputState` / `OutputState` callers see |
| `context.py` | Per-run settings (`user_id`, models, `max_steps`), read via `Runtime[Context]` |
| `settings.py` | Process settings from env / `.env`: timeouts, retries, MCP servers |
| `models.py` | The only place chat models are built |
| `routing.py` | Conditional-edge functions; pure, no I/O |
| `nodes/` | `plan`, `act`, `respond`, each `async (state, runtime) -> update` |
| `agents/` | `create_agent` loops and custom middleware |
| `subgraphs/` | Self-contained subgraphs, as they appear |
| `tools/mcp.py` | MCP client: loads tools from `MCP_SERVERS` and adapts them for LangChain |
| `tools/pinning.py` | Checks what the servers serve against `mcp.lock.json` |
| `tools/local.py` | The agent's own tools: `calculator`, `current_time`, `days_between` |
| `tools/__init__.py` | `get_tools()`: `LOCAL_TOOLS` first, then the MCP servers' tools |
| `services/calculator.py` | Safe arithmetic behind the calculator, with no LangChain imports |
| `memory/` | Per-user long-term memory in the LangGraph store |
| `prompts/` | Prompt templates as Markdown with `$placeholders` |
| `schemas/` | Pydantic models for structured output |
| `tests/unit/` | Offline tests with scripted models and an in-memory stand-in MCP server |
| `tests/integration/` | Tests against the real MCP servers and real models (`make test-live`) |
| `evals/` | Dataset, evaluators and the LangSmith runner |
| `evals/before_after.py` | The same questions without and with the semantic layer |
| `evals/warehouse_server.py` | The "before": a database's raw schema over MCP |
| `scripts/chat.py` | Terminal chat with an in-memory checkpointer and store |
| `scripts/mcp_tools.py` | `make check-tools` and `make approve-tools` |

## The MCP client

- `MCP_SERVERS` maps names to `{"url", "token"}`; the token goes out as a bearer header. With one
  server, tools keep their own names; with several, they're prefixed (`semantido_run_query`).
  A server tool named like a local tool is left out, with a warning in the log.
- Each server's tool list is cached for `MCP_TOOLS_TTL_SECONDS` (300 by default), so tools the
  server adds or changes show up without restarting the agent, once they're approved (see Tool
  pinning below).
- Each server's own usage instructions (sent when the client connects) go into the executor's
  system prompt, so a server like semantido-mcp can say how its tools fit together.
- A server that can't be reached, or rejects the token, is logged and skipped: the planner sees
  fewer tools (or "(none available)") and the run still completes. It's retried on the next call.
- Each tool call opens its own short-lived session, and tool errors come back to the model as
  `Error: ...` text it can react to.
- The client is FastMCP's client-only build (`fastmcp-slim[client]`). It uses mcp 2.x, the same
  major version the Agent Server image ships, so it deploys without dependency conflicts.

## Tool pinning

Tool descriptions, their argument schemas and each server's instructions all go into the
executor's prompt, and a server can change them whenever it likes. `mcp.lock.json` holds the
versions someone approved, and the client checks every tool list it fetches against it, so a
changed description doesn't reach the model before a person has read it.

- **What's pinned:** each tool's title, description, argument schema (with its property
  descriptions) and annotations, and each server's instructions: what the model reads, or what a
  client policy could rely on (`readOnlyHint`, `destructiveHint`). Output schemas, `_meta` and
  icons aren't: results reach the model as text.
- **`MCP_TOOL_PINNING=enforce`** (the default): a new or changed tool is left out until it's
  approved, and so are new or changed instructions; the server's other tools carry on. Each
  difference is logged once, as a warning that names what was left out. `warn` uses everything
  and logs the difference; `off` doesn't check.
- **`make check-tools`** fetches every server in `MCP_SERVERS` and prints what differs from the
  lock: changed tools as a diff, with prose a sentence per line so the changed sentence stands
  out. It exits 1 on any difference, so CI can run it against staging before a deploy.
- **`make approve-tools`** prints the same review, asks, and writes what's served into the lock
  (`--server NAME` for one server, `--yes` to skip the question). Commit the lock with the change
  that needs it: the pull request diff is the second review.
- **Invisible characters are spelled out.** Zero-width characters, bidi controls and Unicode tag
  characters, which can carry a whole sentence a terminal never shows, appear as `<U+XXXX>` in the
  review. Tag characters are also decoded, and the lock stores all of them as `\u` escapes, so
  they show in its diff too. The review also flags text that reads like an instruction to the
  model ("ignore previous instructions", `<IMPORTANT>`, "don't tell the user"): a hint for the
  reviewer, not a filter.
- **What it doesn't cover:** a server that keeps its definitions and changes what its tools do.
  That's down to the server's own checks (semantido-mcp's SQL guard and audit log) and to which
  versions you deploy.

## Common changes

**Add a tool.** A small helper that holds no secrets and only this agent needs goes in-process:
put its logic in `services/`, wrap it with `@tool` in `tools/local.py` and add it to
`LOCAL_TOOLS`. Anything that needs credentials, data or its own dependencies, or that other
clients should share, belongs on an MCP server: add it there, approve it with
`make approve-tools` and commit `mcp.lock.json`; the agent picks it up within the TTL.

**Connect another MCP server.** Add an entry to `MCP_SERVERS` and approve its tools with
`make approve-tools`. Tool names then gain server-name prefixes, which the planner sees
automatically.

**Switch models.** Models are per-run context. Change the defaults in `context.py`, or pass
`context={"model": "openai:<model-name>", "executor_model": "..."}` per run or per assistant.
For a new provider, `uv add langchain-openai` (or similar) and set its API key.

**Add a node.** Write `nodes/<name>.py`, route to it in `routing.py`, wire it in `graph.py`, and
add a scripted-model test to `tests/unit/test_graph.py`.

**Expose the agent over MCP too.** Remove `"http": {"disable_mcp": true}` from `langgraph.json`
and the Agent Server publishes the agent at its `/mcp` endpoint.

**Rename the package.** Rename `src/semantic_agent`, replace `semantic_agent` and `semantic-agent` across the repo
(imports, `pyproject.toml`, `langgraph.json`), then `uv sync`.

## Tests and evals

- `make test` runs the real graph with `ScriptedChatModel` (`tests/fakes.py`): each fake replies
  from a script and records every prompt. Tool calls go over real MCP to an in-memory stand-in
  server (`tests/fixtures/tool_server.py`); one test also uses a real HTTP server with a token.
  Tool pinning is enforced in every unit test, against a lock that approves the stand-in as it's
  served.
- `make test-live` runs `tests/integration`: checks that every server in `MCP_SERVERS` answers
  (a calculation, a guarded query, a query check) and serves what `mcp.lock.json` approves, and
  an end-to-end run on real models (needs provider keys).
- `make eval-local` runs `evals/datasets/smoke.jsonl` through the agent and prints scores.
- `make eval` runs the same dataset as a LangSmith experiment (needs `LANGSMITH_API_KEY`).

## Before and after: the same agent with and without the layer

`make before-after` asks the questions in `evals/datasets/before_after.jsonl` in two setups and
scores every answer. It's the evidence behind the lightning lesson's opening and closing.

- **Before:** the agent gets the `warehouse` server (`evals/warehouse_server.py`): the database's
  table definitions and a `run_query` that runs any SELECT unchecked, like most text-to-SQL setups.
  Use it with demo data only.
- **After:** it gets semantido-mcp over the same database.
- **One shared database.** Both setups must query the *same* SQLite file, or the comparison proves
  nothing. The `warehouse` server reads it from `WAREHOUSE_DB` (default `../../data/markets.db`, the
  file `make demo-db` builds in the semantido-mcp repo root); semantido-mcp serves that same file.
- **Everything else is equal.** The local tools are in both setups, as are any other servers in
  `MCP_SERVERS`, the models, the prompts and the questions. `mcp.lock.json` approves both
  data servers.

```bash
# semantido-mcp:  make demo
# semantic-agent:       make warehouse      (same DB as the demo; WAREHOUSE_DB=... for another file)
make before-after                                   # 4 questions, 5 runs per setup
uv run python -m evals.before_after --question month_on_month --runs 10
```

Each answer is right, near (defensible, but not the layer's definition), wrong (with the mistake
it matches, such as "counted cancelled trades"), unclear (no known figure in it) or error. The
figures come from the demo database, and numbers match at the precision they're given, so "-47%"
counts as the partial-month mistake. The table goes to the terminal; every run, with each tool
call and its result, goes to `evals/results/`. The month question says "Today is 17 December
2026" because the demo data ends on the 16th and semantido-mcp's demo freezes its calendar on
the 17th.

To show the "before" live in Studio, start `make dev` with `MCP_SERVERS` naming `warehouse`
instead of `semantido`, for example
`{"warehouse": {"url": "http://127.0.0.1:8200/mcp"}}`.

## Deployment notes

- Set `MCP_SERVERS` in the deployment's environment, pointing at the deployed semantido-mcp with
  its production token, and leave `CLOCK_TODAY` unset.
- `mcp.lock.json` goes into the image with the project: the generated Dockerfile copies each
  top-level file `.dockerignore` doesn't exclude, and runs from the project root. Where an
  environment's servers serve something else (production's semantido-mcp describes your layer,
  not the demo), approve against them into a file of their own and set `MCP_TOOLS_LOCK` there.
  Run `make check-tools` against them in CI before each deploy.
- `"source": {"kind": "uv"}` in `langgraph.json` makes the image install exactly what `uv.lock` pins.
- `ENV UV_NO_DEV=1` (via `dockerfile_lines`) keeps the dev group out of that export. Without it the
  image would also get langgraph-api, langgraph-cli, pytest and ruff installed over the server.
- Keep `.dockerignore`: the build copies the project directory and doesn't read `.gitignore`, so
  without it a local `.env` with your keys would be baked into the image.
- The exported `graph` has no checkpointer or store, because Agent Server provides both. Scripts and
  tests compile `build_graph()` with their own.
- Nodes are async, so call the graph with `ainvoke` / `astream`.
