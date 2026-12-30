"""The workflow agents should follow: the server's instructions, and the same as a prompt."""

from typing import Any

from fastmcp import FastMCP

from semantido_mcp.layer.catalog import Catalog


def instructions(catalog: Catalog, *, about: str | None = None) -> str:
    """How the tools fit together, sent to clients when they connect."""
    dialect = catalog.dialect or "SQL"
    if not about:
        names = catalog.table_names()
        listed = ", ".join(names[:20]) + (f" and {len(names) - 20} more" if len(names) > 20 else "")
        about = f"{len(names)} table{'s' if len(names) != 1 else ''} ({listed})"
    steps = (
        "To answer a data question: (1) search_schema with the user's business terms; "
        "(2) describe_table for every table you will query, and follow its rules, joins and "
        "time dimension; (3) if the question names a period or a comparison ('this month', "
        "'vs last quarter', 'in November'), call resolve_period and use the filters it returns, "
        "never your own dates; "
    )
    if catalog.runs_queries:
        return (
            f"Semantic layer over {about} in a read-only {dialect} database. {steps}"
            f"(4) run_query with one {dialect} SELECT that aggregates in SQL. "
            "Compute comparisons, shares and percentage changes inside that same query; use "
            "arithmetic tools only to combine results that are already final. Default filters "
            "and privacy rules are enforced by the server, and queries that would double count "
            "across a one-to-many join are refused with the reason: fix and retry."
        )
    return (
        f"Semantic layer over {about} for a {dialect} database. This server doesn't run "
        f"queries. {steps}(4) check_query with one {dialect} SELECT that aggregates in SQL, "
        "then run the SQL it returns (it adds the default filters) with your own database "
        "tool. Compute comparisons, shares and percentage changes inside that same query. "
        "Queries that read restricted columns or the database clock, or that would double "
        "count across a one-to-many join, come back refused with the reason: fix and check "
        "again."
    )


def register(server: FastMCP, guidance: str, *, auth: Any) -> set[str]:
    """Add the answer_data_question prompt: the server's instructions, then the question."""

    @server.prompt(
        name="answer_data_question",
        title="Answer a data question",
        description=(
            "Answer a business question from the data with this server's tools, in the order "
            "they're meant to be used."
        ),
        auth=auth,
    )
    def answer_data_question(question: str) -> str:
        return f"{guidance}\n\nQuestion: {question}"

    return {"answer_data_question"}
