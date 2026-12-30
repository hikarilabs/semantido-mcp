# Changelog

## 0.2.0 - 2026-12-30

- The code is grouped into `tools/`, `layer/`, `sql/` and `access/`. The commands, settings, tools
  and resources are unchanged. Python imports of the moved modules change: for example,
  `semantido_mcp.guard` is now `semantido_mcp.sql.guard`.

## 0.1.0 - 2026-12-30

First release: an MCP server for semantido semantic layers.

- **Tools:** `list_tables`, `search_schema`, `describe_table`, `resolve_period` and
  `check_query`, plus `run_query` when a database is set. All read-only.
- **Resources:** `semantido://layer` (Markdown), `semantido://layer.json`,
  `semantido://concepts`, `semantido://ossie.yaml`, `semantido://lint`, and one
  `semantido://tables/<table>` page per table.
- **Prompt:** `answer_data_question`, with the same workflow as the server instructions.
- **Your layer:** set `SEMANTIDO_MCP_MODELS` (or `--models`) to the module that builds it.
- **Context only:** with no database the server checks SQL but never runs it, and never connects.
- **SQL guard:** one read-only SELECT; known tables only; privacy levels; default filters;
  no double counting across one-to-many joins; no database clock; a row cap. Names match
  without regard to case.
- **semantido 0.7.1** or a later 0.7 release is required. Columns go by their database names, so privacy levels and the
  start-up check hold for columns whose Python attribute has another name.
- **Start-up checks:** no serving a layer with lint errors, or a database that has drifted.
- **Transports:** stdio, and streamable HTTP with `/health`.
- **Callers (HTTP):** a tokens file of per-client tokens stored as hashes, JWTs checked against
  your identity provider with a required audience (no token passthrough), and one shared token
  for development. Scopes split reading the layer from running queries, and a caller only sees
  what it may use. HTTP off loopback refuses to start without one of them.
- **Audit log:** one JSON line per tool call, resource read, prompt and refused token: caller,
  arguments, decision, the SQL actually run, filters applied, row count, timing. Never result
  rows or tokens. To a file (logrotate-friendly) or stderr.
- **CLI:** `serve` (the default), `check` for CI (layer, database, tokens file), and `new-token`.
- **Claude Code hooks** (`semantido-mcp-hook`): deny Bash that goes around the layer, run the
  guard on other servers' SQL tools (refuse, or rewrite with default filters and ask), redact
  secrets and flag instruction-like text in MCP results, and audit each decision. No decision
  prints nothing (never `defer`); unreadable input blocks.
- **Markets demo** in the repository, not in the package: `examples/markets/`.
