"""The resources: the same content as the tools, for hosts that attach context themselves."""

from collections.abc import Callable
from typing import Any

from fastmcp import FastMCP

from semantido_mcp.access.audit import layer_name
from semantido_mcp.context import ServerContext
from semantido_mcp.layer.catalog import Catalog


def register(server: FastMCP, context: ServerContext, *, auth: Any) -> set[str]:
    """Add the whole-layer documents and one page per table; returns their URIs."""
    catalog = context.catalog
    # The Apache Ossie model is named after the last part of the models module ("markets").
    model_name = layer_name(context.settings.models)
    documents: list[tuple[str, str, str, str, str, Callable[[], str]]] = [
        (
            "semantido://layer",
            "layer",
            "Semantic layer",
            "text/markdown",
            "The whole layer as Markdown: tables, columns, joins, rules and concepts.",
            catalog.layer_markdown,
        ),
        (
            "semantido://layer.json",
            "layer-json",
            "Semantic layer (JSON)",
            "application/json",
            "The whole layer as semantido's JSON, for programs.",
            catalog.layer_json,
        ),
        (
            "semantido://concepts",
            "concepts",
            "Business concepts",
            "text/markdown",
            "The concept registry: definitions, synonyms, grain, and how concepts relate.",
            catalog.concepts_markdown,
        ),
        (
            "semantido://ossie.yaml",
            "ossie",
            "Apache Ossie model",
            "application/yaml",
            "The layer as an Apache Ossie semantic model, for BI tools and catalogs.",
            lambda: catalog.ossie_yaml(model_name),
        ),
        (
            "semantido://lint",
            "lint",
            "Lint report",
            "text/markdown",
            "semantido lint findings for this layer (errors stop the server starting).",
            lambda: Catalog.lint_report(context.findings),
        ),
    ]
    documents += [
        (
            f"semantido://tables/{table}",
            f"table/{table}",
            f"Table {table}",
            "text/markdown",
            f"Everything needed to query {table} correctly; the same as describe_table.",
            _bind(catalog.describe, table),
        )
        for table in catalog.table_names()
    ]
    for uri, name, title, mime_type, description, render in documents:
        server.resource(
            uri, name=name, title=title, mime_type=mime_type, description=description, auth=auth
        )(_static(render))
    return {uri for uri, *_ in documents}


def _static(render: Callable[[], str]) -> Callable[[], str]:
    """A plain zero-argument function, so FastMCP registers a static resource."""

    def read() -> str:
        return render()

    return read


def _bind(render: Callable[[str], str], table: str) -> Callable[[], str]:
    return lambda: render(table)
