"""Period phrases to exact dates: parsing, cutting to the data, and fair comparisons."""

from datetime import date, datetime

import pytest

from semantido_mcp.layer.periods import Period, PeriodError, as_date, comparison, predicate, resolve

TODAY = date(2026, 12, 17)
DATA = {"today": TODAY, "data_from": date(2026, 11, 2), "data_through": date(2026, 12, 16)}


def span(phrase: str, **overrides: object) -> tuple[str, str, str | None, str | None]:
    resolved = resolve(phrase, **{**DATA, **overrides})
    other = resolved.comparison
    return (
        resolved.period.start.isoformat(),
        resolved.period.end.isoformat(),
        other.start.isoformat() if other else None,
        other.end.isoformat() if other else None,
    )


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        # A month in progress stops at the last day with data and is compared like for like.
        ("this month", ("2026-12-01", "2026-12-16", "2026-11-01", "2026-11-16")),
        ("Month-to-date", ("2026-12-01", "2026-12-16", "2026-11-01", "2026-11-16")),
        ("mtd", ("2026-12-01", "2026-12-16", "2026-11-01", "2026-11-16")),
        ("this month so far", ("2026-12-01", "2026-12-16", "2026-11-01", "2026-11-16")),
        ("2026-12", ("2026-12-01", "2026-12-16", "2026-11-01", "2026-11-16")),
        # A complete period is compared with the whole previous one.
        ("last month", ("2026-11-01", "2026-11-30", "2026-10-01", "2026-10-31")),
        ("November 2026", ("2026-11-01", "2026-11-30", "2026-10-01", "2026-10-31")),
        ("nov 2026", ("2026-11-01", "2026-11-30", "2026-10-01", "2026-10-31")),
        ("this quarter", ("2026-10-01", "2026-12-16", "2026-07-01", "2026-09-16")),
        ("2026-Q4", ("2026-10-01", "2026-12-16", "2026-07-01", "2026-09-16")),
        ("ytd", ("2026-01-01", "2026-12-16", "2025-01-01", "2025-12-16")),
        # Weeks run Monday to Sunday.
        ("this week", ("2026-12-14", "2026-12-16", "2026-12-07", "2026-12-09")),
        ("last week", ("2026-12-07", "2026-12-13", "2026-11-30", "2026-12-06")),
        # Days and ranges are compared with the same number of days just before.
        ("yesterday", ("2026-12-16", "2026-12-16", "2026-12-15", "2026-12-15")),
        ("last 7 days", ("2026-12-10", "2026-12-16", "2026-12-03", "2026-12-09")),
        ("2026-11-09..2026-11-13", ("2026-11-09", "2026-11-13", "2026-11-04", "2026-11-08")),
        ("2026-11-09 to 2026-11-13", ("2026-11-09", "2026-11-13", "2026-11-04", "2026-11-08")),
    ],
)
def test_resolves_periods_and_comparisons(phrase: str, expected: tuple[str, ...]) -> None:
    assert span(phrase) == expected


def test_same_period_last_year_shifts_both_ends() -> None:
    assert span("this month", compare="same_period_last_year") == (
        "2026-12-01",
        "2026-12-16",
        "2025-12-01",
        "2025-12-16",
    )
    assert span("this month", compare="none")[2:] == (None, None)


def test_today_follows_the_data_when_the_data_lags() -> None:
    resolved = resolve("this month", today=date(2026, 12, 20), data_through=date(2026, 12, 16))
    assert (resolved.as_of, resolved.period.end, resolved.period.complete) == (
        date(2026, 12, 16),
        date(2026, 12, 16),
        False,
    )
    assert "incomplete" in resolved.notes[0]
    assert "not the whole of November 2026" in resolved.notes[1]


def test_like_for_like_clamps_to_shorter_months() -> None:
    march_to_30th = Period("March 2026", date(2026, 3, 1), date(2026, 3, 30), "month", False)
    other = comparison(march_to_30th, "previous")
    assert (other.start, other.end) == (date(2026, 2, 1), date(2026, 2, 28))
    leap_february = Period("February 2024", date(2024, 2, 1), date(2024, 2, 29), "month")
    other = comparison(leap_february, "same_period_last_year")
    assert (other.start, other.end) == (date(2023, 2, 1), date(2023, 2, 28))


def test_flags_periods_that_start_before_the_data() -> None:
    # 1 November 2026 is a Sunday, so the data starting on the 2nd misses no business day.
    assert not any("starts on" in note for note in resolve("this month", **DATA).notes)

    notes = resolve("last month", **DATA).notes
    assert any("There is no data for the comparison period" in note for note in notes)

    notes = resolve("this month", **{**DATA, "data_from": date(2026, 11, 5)}).notes
    assert any("first 3 business day(s): its total is understated" in note for note in notes)

    notes = resolve("this quarter", **DATA).notes
    assert any("Q4 2026 has no rows for its first 22 business day(s)" in note for note in notes)


@pytest.mark.parametrize(
    ("phrase", "message"),
    [
        ("today", "2026-12-17 has no data yet: the data runs to 2026-12-16"),
        ("2027", "2027 has no data yet"),
        ("last year", "2025 has no data: the data starts on 2026-11-02"),
        ("next month", "can't read the period 'next month'; use one of"),
        ("2026-13", "not a valid date: 2026-13-01"),
        ("last 0 days", "at least 1"),
        ("2026-12-10..2026-12-01", "ends before it starts"),
    ],
)
def test_explains_what_it_cannot_resolve(phrase: str, message: str) -> None:
    with pytest.raises(PeriodError, match=message):
        resolve(phrase, **DATA)


def test_filters_select_whole_days_for_dates_and_timestamps() -> None:
    december = Period("December 2026", date(2026, 12, 1), date(2026, 12, 16), "month", False)
    assert predicate("trade_date", "DATE", december) == (
        "trade_date BETWEEN '2026-12-01' AND '2026-12-16'"
    )
    assert predicate("reported_at", "TIMESTAMP", december) == (
        "reported_at >= '2026-12-01' AND reported_at < '2026-12-17'"
    )


@pytest.mark.parametrize(
    "value",
    ["2026-12-16", "2026-12-16 09:30:00.000000", date(2026, 12, 16), datetime(2026, 12, 16, 9)],
)
def test_reads_dates_the_way_databases_return_them(value: object) -> None:
    assert as_date(value) == date(2026, 12, 16)
