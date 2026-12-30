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

The database is optional: without one the server checks SQL and returns it for you to run.

**Documentation: [docs.semantido.ai/mcp](https://docs.semantido.ai/mcp/overview/)**

## Install

```bash
pip install semantido-mcp      # or: uv add semantido-mcp
```

Requires Python 3.11 or later, and `semantido>=0.7.1,<0.8`.

## Serve your own layer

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
semantido-mcp check --models myapp.semantic   # lint the layer; exits 1 on errors, for CI
semantido-mcp --models myapp.semantic         # serve it over stdio
```

Add `--database-url` to let agents run queries, using a role that can only SELECT.

## Try the demo

The markets demo is in the repository, not in the PyPI package: four tables of trading data with
the traps agents fall into. To run it in Claude Code from a clone:

```bash
git clone https://github.com/hikarilabs/semantido-mcp.git
cd semantido-mcp
uv run python -m examples.markets.data ~/semantido-demo/markets.db
claude mcp add --transport stdio semantido-demo -- \
  uv run --directory "$PWD" semantido-mcp --models examples.markets \
  --database-url "sqlite:///$HOME/semantido-demo/markets.db" --today 2026-12-17
```

The [quickstart](https://docs.semantido.ai/mcp/quickstart/) has the Claude Desktop config, the demo over HTTP, and what
to ask it.

## Documentation

| Page | Covers |
|---|---|
| [Quickstart](https://docs.semantido.ai/mcp/quickstart/) | The demo in Claude Code, Claude Desktop and over HTTP |
| [Serve your own layer](https://docs.semantido.ai/mcp/your-own-layer/) | `--models`, `check`, databases |
| [Deploy](https://docs.semantido.ai/mcp/deploy/) | HTTP, Docker, tokens and JWTs, the audit log |
| [Tools and resources](https://docs.semantido.ai/mcp/tools-and-resources/) | What agents and hosts get, and how periods resolve |
| [The SQL guard](https://docs.semantido.ai/mcp/sql-guard/) | What is refused and what is rewritten |
| [Claude Code hooks](https://docs.semantido.ai/mcp/claude-code-hooks/) | The same rules for Bash and other SQL tools |
| [Settings](https://docs.semantido.ai/mcp/settings/) | Every variable and flag |

The pages live in the [semantido repository](https://github.com/hikarilabs/semantido/tree/main/docs/mcp).
A change here to a tool, setting or rule needs a change there too.

## Layout

| Path | What lives there |
|---|---|
| `server.py`, `context.py` | `build_server()`: start-up checks, wiring, `/health`; and what the parts below share |
| `tools/` | The tools: `schema.py` (list, search, describe), `period.py`, `query.py` (check, run) |
| `resources.py`, `prompts.py` | The resources; the server instructions and the prompt |
| `layer/` | `loader.py` (`--models` to a `SemanticLayer`), `catalog.py` (listing, search, Markdown), `periods.py` (period phrases to exact dates) |
| `sql/` | `guard.py` (the SQL guard), `database.py` (read-only engine, timed fetch, schema drift) |
| `access/` | `auth.py` (tokens file, JWTs, the shared token), `audit.py` and `middleware.py` (the audit log) |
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

Licensed under Apache 2.0.
