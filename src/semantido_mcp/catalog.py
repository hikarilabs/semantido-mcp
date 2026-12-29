"""Read side of the semantido layer: table listing, term search, per-table context, and the
whole-layer documents the server publishes as resources."""

import re
from collections.abc import Sequence
from typing import Any

from semantido import SemanticLayer
from semantido.exporters import (
    to_json,
    to_markdown,
    to_markdown_concepts,
    to_markdown_tables,
    to_ossie_yaml,
)
from semantido.lint import Finding

PRIVACY_ORDER = ["PUBLIC", "INTERNAL", "RESTRICTED", "CONFIDENTIAL"]
STOPWORDS = {
    "a", "an", "and", "are", "by", "did", "do", "does", "each", "for", "from", "how", "in", "is",
    "many", "me", "much", "of", "on", "or", "per", "show", "the", "to", "total", "was", "were",
    "what", "which", "who", "with",
}  # fmt: skip
WEIGHTS = {"name": 3, "synonym": 3, "concept": 2, "example value": 2, "description": 1}


def _stem(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith("s") and not word.endswith("ss") and len(word) > 3:
        return word[:-1]
    return word


def _words(text: str) -> set[str]:
    return {_stem(word) for word in re.findall(r"[a-z0-9]+", text.lower())}


class Catalog:
    def __init__(
        self,
        layer: SemanticLayer,
        *,
        dialect: str,
        max_privacy_level: str = "INTERNAL",
        runs_queries: bool = True,
    ) -> None:
        """`dialect` is the SQL dialect name ("" when unknown); `runs_queries` says whether this
        server executes SQL or only checks it (context only)."""
        self.layer = layer
        self.dialect = dialect
        self.runs_queries = runs_queries
        data = layer.to_dict()
        self._tables: dict[str, dict[str, Any]] = data["tables"]
        # SQL identifiers are matched without regard to case; this maps back to the layer's own.
        self._names = {name.lower(): name for name in self._tables}
        self._relationships: list[dict[str, Any]] = data.get("relationships", [])
        self._concepts: dict[str, dict[str, Any]] = data.get("concepts", {}).get("concepts", {})
        allowed = PRIVACY_ORDER.index(max_privacy_level.upper())
        self._blocked = {
            name: {
                column["name"]: column["privacy_level"]
                for column in table["columns"]
                if column.get("privacy_level")
                and PRIVACY_ORDER.index(column["privacy_level"].upper()) > allowed
            }
            for name, table in self._tables.items()
        }

    # Lookups used by the SQL guard and the start-up checks ---------------------------------

    def table_names(self) -> list[str]:
        return sorted(self._tables)

    def table_key(self, name: str) -> str | None:
        """The layer's name for a table, matched without regard to case; None if unknown."""
        return self._names.get(name.lower())

    def columns(self, table: str) -> set[str]:
        return {column["name"] for column in self._tables[table]["columns"]}

    def physical_columns(self) -> dict[str, set[str]]:
        """Every table the layer describes, with its columns: what the database must have."""
        return {name: self.columns(name) for name in self.table_names()}

    def sql_filters(self, table: str) -> list[str]:
        return list(self._tables.get(table, {}).get("sql_filters") or [])

    def blocked_columns(self, table: str) -> dict[str, str]:
        return self._blocked.get(table, {})

    def time_dimension(self, table: str) -> tuple[str, str, str | None] | None:
        """(column, data type, grain) of the table's business time axis, if it has one."""
        info = self._tables[table]
        if not (name := info.get("time_dimension")):
            return None
        column = next(column for column in info["columns"] if column["name"] == name)
        return name, column.get("data_type") or "DATE", column.get("time_grain")

    def one_to_many(self) -> set[tuple[str, str]]:
        """(one side, many side) table pairs: joining them repeats the one-side rows."""
        return {
            (rel["from_table"], rel["to_table"])
            for rel in self._relationships
            if rel.get("relationship_type") == "one-to-many"
        }

    # What agents see through tools ---------------------------------------------------------

    def summaries(self) -> list[dict[str, Any]]:
        return [
            {
                "table": name,
                "description": table.get("description"),
                "concept": table.get("concept"),
                "time_dimension": table.get("time_dimension"),
                "default_filters": table.get("sql_filters") or [],
            }
            for name, table in sorted(self._tables.items())
        ]

    def search(self, query: str, *, limit: int = 8) -> list[dict[str, Any]]:
        """Tables, columns and concepts matching the query's words, best match first."""
        terms = {_stem(word) for word in re.findall(r"[a-z0-9]+", query.lower())} - STOPWORDS
        hits: list[dict[str, Any]] = []
        for name, table in self._tables.items():
            fields = {
                "name": [name],
                "synonym": table.get("synonyms") or [],
                "concept": [table.get("concept") or ""],
                "description": [
                    table.get("description") or "",
                    table.get("business_context") or "",
                ],
            }
            self._add_hit(hits, terms, fields, {"table": name, "about": table.get("description")})
            for column in table["columns"]:
                fields = {
                    "name": [column["name"]],
                    "synonym": column.get("synonyms") or [],
                    "concept": [column.get("concept") or ""],
                    "example value": [str(value) for value in column.get("sample_values") or []],
                    "description": [column.get("description") or ""],
                }
                about = {
                    "table": name,
                    "column": column["name"],
                    "about": column.get("description"),
                }
                self._add_hit(hits, terms, fields, about)
        for concept_id, concept in self._concepts.items():
            fields = {
                "name": [concept_id, concept.get("label") or ""],
                "synonym": concept.get("synonyms") or [],
                "description": [concept.get("definition") or ""],
            }
            self._add_hit(
                hits, terms, fields, {"concept": concept_id, "about": concept.get("definition")}
            )
        hits.sort(key=lambda hit: -hit.pop("_score"))
        return hits[:limit]

    def describe(self, table: str) -> str:
        """semantido's own Markdown for the table and its joins, plus what the server enforces."""
        sub_layer = SemanticLayer(
            tables={table: self.layer.tables[table]},
            relationships=[rel for rel in self.layer.relationships if rel.from_table == table],
        )
        markdown = to_markdown_tables(sub_layer).split("\n## Summary")[0]
        sections = [markdown[markdown.index("### ") :].rstrip()]  # drop the document preamble

        if self.layer.concept_registry is not None:
            concept_blocks = [
                "### `" + block.rstrip()
                for block in to_markdown_concepts(self.layer).split("\n### `")[1:]
                if re.search(rf"\*\*Realized by\*\*:.*\b{re.escape(table)}\b", block)
            ]
            if concept_blocks:
                sections.append("#### Business concepts\n\n" + "\n\n".join(concept_blocks))

        enforced = [f"- SQL dialect: {self.dialect or 'not set (generic SQL)'}."]
        if self.dialect == "sqlite":
            enforced.append(
                "- SQLite dates are ISO text: bucket months with strftime('%Y-%m', col); "
                "there is no DATE_TRUNC or EXTRACT."
            )
        if axis := self.time_dimension(table):
            enforced.append(
                f"- Relative periods on {axis[0]} ('this month', 'last quarter', 'year to date'): "
                "call resolve_period and use the filters it returns. SQL that reads the "
                "database clock (CURRENT_DATE, date('now')) is refused."
            )
        if filters := self.sql_filters(table):
            condition = " AND ".join(filters)
            enforced.append(
                f"- Default filters, applied automatically: {condition}"
                if self.runs_queries
                else f"- Default filters: {condition}. check_query adds them to your SQL: run "
                "the SQL it returns."
            )
        if blocked := self.blocked_columns(table):
            listed = ", ".join(f"{column} ({level})" for column, level in blocked.items())
            enforced.append(f"- Not queryable through this server: {listed}")
        sections.append("#### Enforced by semantido-mcp\n" + "\n".join(enforced))
        return "\n\n".join(sections)

    # Whole-layer documents, published as resources -----------------------------------------

    def layer_markdown(self) -> str:
        return to_markdown(self.layer)

    def layer_json(self) -> str:
        return to_json(self.layer)

    def concepts_markdown(self) -> str:
        if self.layer.concept_registry is None:
            return "# Concepts\n\nThis layer has no concept registry.\n"
        return to_markdown_concepts(self.layer)

    def ossie_yaml(self, model_name: str) -> str:
        return to_ossie_yaml(self.layer, model_name=model_name)

    @staticmethod
    def lint_report(findings: Sequence[Finding]) -> str:
        if not findings:
            return "# semantido lint\n\nNo findings: the layer lints clean.\n"
        lines = "\n".join(f"- {finding}" for finding in findings)
        return f"# semantido lint\n\n{len(findings)} finding(s):\n\n{lines}\n"

    @staticmethod
    def _add_hit(
        hits: list[dict[str, Any]],
        terms: set[str],
        fields: dict[str, list[str]],
        hit: dict[str, Any],
    ) -> None:
        score, matched = 0, []
        for kind, values in fields.items():
            for value in values:
                found = terms & _words(value)
                if found:
                    score += WEIGHTS[kind] * len(found)
                    matched.append(f"{kind}: {value}")
        if score:
            hits.append({**hit, "matched": matched[:3], "_score": score})
