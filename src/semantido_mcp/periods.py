"""Relative periods ("this month", "last quarter", "2026-11") as exact dates, with comparisons.

A period phrase means nothing until three things are fixed: which day is today, how far the
data goes, and what a fair comparison is. This module fixes all three in one place, so an agent
never works dates out for itself:

- Today comes from the server (its business timezone, or a frozen date for demos and tests).
- A period that runs past the last day with data stops there, and is marked incomplete.
- An incomplete period is compared with the same stretch of the previous one: 1-16 December
  with 1-16 November, not with the whole of November.
- A period that starts before the data does gets a note saying how many business days it's
  missing. Trades book on weekdays, so weekend days before the first row don't count.
"""

import calendar
import re
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Literal

Compare = Literal["previous", "same_period_last_year", "none"]
Unit = Literal["day", "week", "month", "quarter", "year", "range"]

UNIT_MONTHS = {"month": 1, "quarter": 3, "year": 12}
WEEKEND = frozenset({5, 6})  # Saturday, Sunday
MONTH_NUMBERS = {
    name.lower(): number
    for names in (calendar.month_name, calendar.month_abbr)
    for number, name in enumerate(names)
    if name
}
SUPPORTED = (
    "today, yesterday, this/last week, this/last month, this/last quarter, this/last year, "
    "month to date (also wtd, mtd, qtd, ytd), last N days, 2026, 2026-Q4, 2026-11, "
    "November 2026, 2026-11-03, 2026-11-01..2026-11-15"
)


class PeriodError(ValueError):
    """The phrase can't be read, or the period has no data yet. The message says what to do."""


@dataclass(frozen=True)
class Period:
    label: str
    start: date
    end: date
    """Inclusive."""
    unit: Unit
    complete: bool = True

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1


@dataclass(frozen=True)
class Resolution:
    period: Period
    comparison: Period | None
    basis: str | None
    """How the comparison period was chosen, in words."""
    as_of: date
    """The last day the period can include: today, or the last day with data if that's earlier."""
    notes: list[str]


def resolve(
    phrase: str,
    *,
    today: date,
    data_from: date | None = None,
    data_through: date | None = None,
    compare: Compare = "previous",
) -> Resolution:
    as_of = min(today, data_through) if data_through else today
    period = parse(phrase, today=today, as_of=as_of)
    if period.start > as_of:
        raise PeriodError(
            f"{period.label} has no data yet: the data runs to {as_of.isoformat()}"
            if data_through
            else f"{period.label} is in the future"
        )
    if data_from and period.end < data_from:
        raise PeriodError(f"{period.label} has no data: the data starts on {data_from.isoformat()}")
    notes = []
    if period.end > as_of:
        period = replace(period, end=as_of, complete=False)
        notes.append(
            f"{period.label} is incomplete: the data runs to {as_of.isoformat()}, so the period "
            f"is {period.start.isoformat()} to {period.end.isoformat()}."
        )
    other = comparison(period, compare)
    if other and not period.complete and period.unit not in ("day", "range"):
        notes.append(
            f"Compared with the same days of {other.label} ({other.start.isoformat()} to "
            f"{other.end.isoformat()}), not the whole of {other.label}."
        )
    if data_from and (missing := _business_days(period.start, data_from)):
        notes.append(
            f"The data starts on {data_from.isoformat()}, so {period.label} has no rows for its "
            f"first {missing} business day(s): say so when you report it."
        )
    if other and data_from and other.end < data_from:
        notes.append(
            f"There is no data for the comparison period ({other.start.isoformat()} to "
            f"{other.end.isoformat()}): the data starts on {data_from.isoformat()}, so there is "
            "nothing to compare with."
        )
    elif other and data_from and (missing := _business_days(other.start, data_from)):
        notes.append(
            f"The data starts on {data_from.isoformat()}, so the comparison period has no rows "
            f"for its first {missing} business day(s): its total is understated, so don't report "
            "a change against it."
        )
    return Resolution(period, other, _basis(period, compare) if other else None, as_of, notes)


def parse(phrase: str, *, today: date, as_of: date) -> Period:
    """The calendar period a phrase names, in full; `resolve` cuts it to the data."""
    text = _normalise(phrase)
    if text == "today":
        return _unit("day", today)
    if text == "yesterday":
        return _unit("day", today - timedelta(days=1))
    if match := re.fullmatch(
        r"(?:this|current) (week|month|quarter|year)|(week|month|quarter|year) to date|([wmqy])td",
        text,
    ):
        short = {"w": "week", "m": "month", "q": "quarter", "y": "year"}
        return _unit(match.group(1) or match.group(2) or short[match.group(3)], today)
    if match := re.fullmatch(r"(?:last|previous|prior) (week|month|quarter|year)", text):
        current = _unit(match.group(1), today)
        return _unit(match.group(1), current.start - timedelta(days=1))
    if match := re.fullmatch(r"(?:last|past|previous|trailing) (\d{1,4}) days?", text):
        count = int(match.group(1))
        if count < 1:
            raise PeriodError("the number of days must be at least 1")
        return Period(f"last {count} days", as_of - timedelta(days=count - 1), as_of, "range")
    if match := re.fullmatch(r"(\d{4})", text):
        return _unit("year", _date(int(match.group(1)), 1, 1))
    if match := re.fullmatch(r"(\d{4}) ?-? ?q([1-4])|q([1-4]) (\d{4})", text):
        year = int(match.group(1) or match.group(4))
        quarter = int(match.group(2) or match.group(3))
        return _unit("quarter", _date(year, 3 * quarter - 2, 1))
    if match := re.fullmatch(r"(\d{4})-(\d{2})", text):
        return _unit("month", _date(int(match.group(1)), int(match.group(2)), 1))
    if (match := re.fullmatch(r"([a-z]+) (\d{4})", text)) and match.group(1) in MONTH_NUMBERS:
        return _unit("month", _date(int(match.group(2)), MONTH_NUMBERS[match.group(1)], 1))
    if match := re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", text):
        return _unit("day", _date(*map(int, match.groups())))
    if match := re.fullmatch(r"(\d{4}-\d{2}-\d{2}) ?(?:\.\.|to) ?(\d{4}-\d{2}-\d{2})", text):
        start, end = (_iso(value) for value in match.groups())
        if start > end:
            raise PeriodError(f"the range {phrase!r} ends before it starts")
        return Period(f"{start.isoformat()} to {end.isoformat()}", start, end, "range")
    raise PeriodError(f"can't read the period {phrase!r}; use one of: {SUPPORTED}")


def comparison(period: Period, compare: Compare) -> Period | None:
    """The period to compare with: the previous one, or the same dates a year earlier.

    An incomplete period is compared with the same stretch of the previous one, a complete one
    with the whole previous one, and a day or range with the same number of days before it.
    """
    if compare == "none":
        return None
    if compare == "same_period_last_year":
        start, end = _shift_months(period.start, -12), _shift_months(period.end, -12)
    elif period.unit in ("day", "range"):
        end = period.start - timedelta(days=1)
        start = end - timedelta(days=period.days - 1)
    elif period.unit == "week":
        start, end = period.start - timedelta(days=7), period.end - timedelta(days=7)
    else:
        months = UNIT_MONTHS[period.unit]
        start = _shift_months(period.start, -months)
        if period.complete:
            end = period.start - timedelta(days=1)
        else:
            end = _shift_months(period.end, -months)
    return Period(_label(period.unit, start, end), start, end, period.unit)


def predicate(column: str, data_type: str, period: Period) -> str:
    """A SQL condition selecting the period on a time column: whole days for DATE columns."""
    if data_type.upper() == "DATE":
        return f"{column} BETWEEN '{period.start.isoformat()}' AND '{period.end.isoformat()}'"
    after = period.end + timedelta(days=1)
    return f"{column} >= '{period.start.isoformat()}' AND {column} < '{after.isoformat()}'"


def as_date(value: object) -> date | None:
    """A date from what a database returns for MIN/MAX of a date or timestamp column."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return _iso(str(value)[:10])


# Helpers -----------------------------------------------------------------------------------


def _business_days(start: date, stop: date) -> int:
    """Weekdays from start up to, not including, stop (0 when stop isn't after start)."""
    return sum(
        (start + timedelta(days=offset)).weekday() not in WEEKEND
        for offset in range(max(0, (stop - start).days))
    )


def _basis(period: Period, compare: Compare) -> str:
    if compare == "same_period_last_year":
        return "the same dates a year earlier"
    if period.unit in ("day", "range"):
        return f"the {period.days} day{'s' if period.days > 1 else ''} immediately before"
    if period.complete:
        return f"the previous {period.unit}"
    return f"the same days of the previous {period.unit}"


def _normalise(phrase: str) -> str:
    text = " ".join(phrase.lower().replace("_", " ").replace("-to-", " to ").split())
    return re.sub(r" so far$", "", re.sub(r"^the ", "", text))


def _unit(unit: str, day: date) -> Period:
    if unit == "day":
        start = end = day
    elif unit == "week":
        start = day - timedelta(days=day.weekday())
        end = start + timedelta(days=6)
    else:
        months = UNIT_MONTHS[unit]
        start = date(day.year, (day.month - 1) // months * months + 1, 1)
        end = _shift_months(start, months) - timedelta(days=1)
    return Period(_label(unit, start, end), start, end, unit)


def _label(unit: str, start: date, end: date) -> str:
    if unit == "day":
        return start.isoformat()
    if unit == "week":
        return f"the week of {start.isoformat()}"
    if unit == "month":
        return f"{calendar.month_name[start.month]} {start.year}"
    if unit == "quarter":
        return f"Q{(start.month - 1) // 3 + 1} {start.year}"
    if unit == "year":
        return str(start.year)
    return f"{start.isoformat()} to {end.isoformat()}"


def _shift_months(day: date, months: int) -> date:
    """The same day `months` later (or earlier), clamped to the length of the target month."""
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


def _date(year: int, month: int, day: int) -> date:
    try:
        return date(year, month, day)
    except ValueError as exc:
        raise PeriodError(f"not a valid date: {year:04d}-{month:02d}-{day:02d}") from exc


def _iso(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise PeriodError(f"not a valid date: {value}") from exc
