"""Periods to exact dates: resolve_period. The date arithmetic is in layer/periods.py."""

from typing import Any

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from semantido_mcp.context import ServerContext
from semantido_mcp.layer import periods
from semantido_mcp.tools.annotations import READ_ONLY


def register(server: FastMCP, context: ServerContext, *, auth: Any) -> set[str]:
    catalog, runs_queries = context.catalog, context.runs_queries

    async def resolve_period(
        table: str, period: str, compare: periods.Compare = "previous"
    ) -> dict[str, Any]:
        """Exact dates and SQL filters for a period on a table's time axis, plus what to compare
        it with. Call it whenever a question names a period or a comparison.

        period: "this month", "last quarter", "year to date", "last 30 days", "2026-11",
        "November 2026", "2026-Q4", "2026-11-01..2026-11-15", ...
        compare: "previous" (the period before; like for like when this one is incomplete),
        "same_period_last_year", or "none".

        A period that runs past the last day with data stops there and is marked incomplete,
        and is compared with the same days of the previous one, not the whole of it.
        """
        name = context.known_table(table)
        if (axis := catalog.time_dimension(name)) is None:
            dated = [
                f"{other} ({found[0]})"
                for other in catalog.table_names()
                if (found := catalog.time_dimension(other))
            ]
            raise ToolError(
                f"{name} has no time dimension; filter on a related table that has one: "
                + (", ".join(dated) or "none of the tables has one")
            )
        column, data_type, grain = axis
        data_from = data_through = None
        if runs_queries:
            _, bounds = await context.execute(f"SELECT MIN({column}), MAX({column}) FROM {name}", 1)
            data_from, data_through = (periods.as_date(value) for value in bounds.rows[0])
        today = context.settings.current_date()
        try:
            resolved = periods.resolve(
                period,
                today=today,
                data_from=data_from,
                data_through=data_through,
                compare=compare,
            )
        except periods.PeriodError as exc:
            raise ToolError(str(exc)) from exc

        def dates(span: periods.Period) -> dict[str, Any]:
            return {
                "label": span.label,
                "start": span.start.isoformat(),
                "end": span.end.isoformat(),
                "days": span.days,
                "filter": periods.predicate(column, data_type, span),
            }

        notes = list(resolved.notes)
        if not runs_queries:
            notes.append(
                "No database is connected here, so the period isn't cut to the last day with "
                "data: check how far the data goes before calling the period complete."
            )
        notes.append(
            f"Use these filters in {'run_query' if runs_queries else 'your SQL'} rather than "
            "your own dates (prefix the column with your table alias if you use one). For a "
            "comparison, compute both periods and the change in ONE SELECT: SUM(CASE WHEN "
            "<period filter> THEN <measure> END) next to SUM(CASE WHEN <comparison filter> "
            "THEN <measure> END)."
        )
        main, other = resolved.period, resolved.comparison
        return {
            "table": name,
            "time_dimension": column,
            "grain": grain,
            "today": today.isoformat(),
            "data_from": data_from.isoformat() if data_from else None,
            "data_through": data_through.isoformat() if data_through else None,
            "period": {**dates(main), "complete": main.complete},
            "comparison": {**dates(other), "basis": resolved.basis} if other else None,
            "notes": notes,
        }

    server.tool(resolve_period, annotations=READ_ONLY, auth=auth)
    return {"resolve_period"}
