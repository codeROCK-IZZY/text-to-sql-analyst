from datetime import date

import pytest

from sqlanalyst.timeparse import parse

AS_OF = date(2026, 6, 30)


@pytest.mark.parametrize(
    ("text", "start", "end"),
    [
        ("revenue last month", date(2026, 5, 1), date(2026, 6, 1)),
        ("orders last quarter", date(2026, 1, 1), date(2026, 4, 1)),
        ("sales last year", date(2025, 1, 1), date(2026, 1, 1)),
        ("orders this year", date(2026, 1, 1), date(2026, 7, 1)),
        ("revenue year to date", date(2026, 1, 1), date(2026, 7, 1)),
        ("revenue in the last 30 days", date(2026, 6, 1), date(2026, 7, 1)),
        ("revenue in the last 90 days", date(2026, 4, 2), date(2026, 7, 1)),
        ("orders over the last 3 months", date(2026, 4, 1), date(2026, 7, 1)),
        ("sales in q4 2025", date(2025, 10, 1), date(2026, 1, 1)),
        ("sales in the second quarter of 2025", date(2025, 4, 1), date(2025, 7, 1)),
        ("tea in march 2026", date(2026, 3, 1), date(2026, 4, 1)),
        ("tea in september", date(2025, 9, 1), date(2025, 10, 1)),
        ("since january 2026", date(2026, 1, 1), date(2026, 7, 1)),
        ("since 2025", date(2025, 1, 1), date(2026, 7, 1)),
        ("revenue in 2024", date(2024, 1, 1), date(2025, 1, 1)),
    ],
)
def test_periods_are_half_open(text: str, start: date, end: date) -> None:
    tr, _rest = parse(text, AS_OF)
    assert tr is not None
    assert (tr.start, tr.end) == (start, end)


def test_matched_phrase_is_removed() -> None:
    _tr, rest = parse("revenue by region last quarter", AS_OF)
    assert rest == "revenue by region"


@pytest.mark.parametrize("text", ["what will revenue be next quarter", "forecast orders", "predict sales"])
def test_future_is_flagged(text: str) -> None:
    tr, _ = parse(text, AS_OF)
    assert tr is not None and tr.future


def test_may_as_a_verb_is_not_a_month() -> None:
    tr, _ = parse("which products may sell best", AS_OF)
    assert tr is None


def test_no_time_phrase() -> None:
    assert parse("revenue by region", AS_OF) == (None, "revenue by region")
