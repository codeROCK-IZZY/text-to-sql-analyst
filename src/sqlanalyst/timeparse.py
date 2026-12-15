"""Turn English time phrases into a half-open date range [start, end), relative to the data's as-of date.

Conventions (documented in docs/DESIGN.md): "last month/quarter/year" are previous *calendar* periods;
"last N days/weeks/months" are rolling windows ending on the as-of date; "this year" runs to the as-of date.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

MONTHS = {
    name: i
    for i, names in enumerate(
        [
            ("january", "jan"),
            ("february", "feb"),
            ("march", "mar"),
            ("april", "apr"),
            ("may",),
            ("june", "jun"),
            ("july", "jul"),
            ("august", "aug"),
            ("september", "sep", "sept"),
            ("october", "oct"),
            ("november", "nov"),
            ("december", "dec"),
        ],
        start=1,
    )
    for name in names
}
_MONTH_RE = "|".join(sorted(MONTHS, key=len, reverse=True))
NUMBERS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "a": 1,
}
_NUM_RE = r"\d+|" + "|".join(NUMBERS)
_ORDINAL_Q = {"first": 1, "second": 2, "third": 3, "fourth": 4, "1st": 1, "2nd": 2, "3rd": 3, "4th": 4}


@dataclass(frozen=True)
class TimeRange:
    start: date | None
    end: date | None
    text: str  # what was recognised, for the explanation shown to the user
    future: bool = False


def _num(s: str) -> int:
    return int(s) if s.isdigit() else NUMBERS[s]


def _add_months(d: date, n: int) -> date:
    m = d.month - 1 + n
    y = d.year + m // 12
    return date(y, m % 12 + 1, 1) if d.day == 1 else date(y, m % 12 + 1, min(d.day, 28))


def _month_start(d: date) -> date:
    return d.replace(day=1)


def _quarter_start(d: date) -> date:
    return date(d.year, 3 * ((d.month - 1) // 3) + 1, 1)


def _latest_month(month: int, as_of: date) -> int:
    """Year of the most recent occurrence of ``month`` that has started by the as-of date."""
    return as_of.year if month <= as_of.month else as_of.year - 1


def parse(text: str, as_of: date) -> tuple[TimeRange | None, str]:
    """Find the first time expression in ``text`` (lower-case). Returns it and the text with it removed."""
    end_all = as_of + timedelta(days=1)

    def rolling(m: re.Match[str]) -> TimeRange:
        n, unit = _num(m["n"]), m["unit"]
        if unit == "day":
            start = end_all - timedelta(days=n)
        elif unit == "week":
            start = end_all - timedelta(weeks=n)
        elif unit == "month":
            start = _add_months(end_all, -n)
        elif unit == "quarter":
            start = _add_months(end_all, -3 * n)
        else:
            start = _add_months(end_all, -12 * n)
        return TimeRange(start, end_all, m[0].strip())

    def previous(m: re.Match[str]) -> TimeRange:
        unit = m["unit"]
        if unit == "month":
            end = _month_start(as_of)
            return TimeRange(_add_months(end, -1), end, m[0].strip())
        if unit == "quarter":
            end = _quarter_start(as_of)
            return TimeRange(_add_months(end, -3), end, m[0].strip())
        if unit == "week":
            end = as_of - timedelta(days=as_of.weekday()) + timedelta(days=0)
            return TimeRange(end - timedelta(weeks=1), end, m[0].strip())
        return TimeRange(date(as_of.year - 1, 1, 1), date(as_of.year, 1, 1), m[0].strip())

    def current(m: re.Match[str]) -> TimeRange:
        unit = m["unit"]
        start = {
            "month": _month_start(as_of),
            "quarter": _quarter_start(as_of),
            "year": date(as_of.year, 1, 1),
            "week": as_of - timedelta(days=as_of.weekday()),
        }[unit]
        return TimeRange(start, end_all, m[0].strip())

    def since(m: re.Match[str]) -> TimeRange:
        if m["mon"]:
            month = MONTHS[m["mon"]]
            year = int(m["yr"]) if m["yr"] else _latest_month(month, as_of)
            start = date(year, month, 1)
        else:
            start = date(int(m["yr"]), 1, 1)
        return TimeRange(start, end_all, m[0].strip())

    def quarter(m: re.Match[str]) -> TimeRange:
        q = int(m["q"]) if m["q"] else _ORDINAL_Q[m["ord"]]
        latest = as_of.year if date(as_of.year, 3 * q - 2, 1) <= as_of else as_of.year - 1
        year = int(m["yr"]) if m["yr"] else latest
        start = date(year, 3 * q - 2, 1)
        return TimeRange(start, _add_months(start, 3), m[0].strip())

    def month_year(m: re.Match[str]) -> TimeRange:
        month = MONTHS[m["mon"]]
        year = int(m["yr"]) if m["yr"] else _latest_month(month, as_of)
        start = date(year, month, 1)
        return TimeRange(start, _add_months(start, 1), m[0].strip())

    def year(m: re.Match[str]) -> TimeRange:
        y = int(m["yr"])
        return TimeRange(date(y, 1, 1), date(y + 1, 1, 1), m[0].strip())

    def all_time(m: re.Match[str]) -> TimeRange:
        return TimeRange(None, None, m[0].strip())

    def future(m: re.Match[str]) -> TimeRange:
        return TimeRange(None, None, m[0].strip(), future=True)

    unit = r"(?P<unit>day|week|month|quarter|year)s?"
    rules: list[tuple[str, object]] = [
        (
            rf"\b(?:next|coming|upcoming|following)\s+(?:(?:{_NUM_RE})\s+)?{unit}'?s?\b|\btomorrow\b|\bforecast\w*|"
            r"\bpredict\w*|\bwill\b",
            future,
        ),
        (rf"\b(?:last|past|previous|prior|trailing)\s+(?P<n>{_NUM_RE})\s+{unit}\b", rolling),
        (rf"\b(?:last|previous|prior)\s+{unit}\b", previous),
        (rf"\b(?:this|current|so far this)\s+{unit}(?:\s+so far)?\b", current),
        (r"\b(?P<u>year|quarter|month)[\s-]+to[\s-]+date\b|\b(?P<u2>ytd|qtd|mtd)\b", None),
        (rf"\bsince\s+(?:(?P<mon>{_MONTH_RE})\s*(?:of\s+)?(?P<yr>20\d\d)?|(?P<yr2>20\d\d))\b", since),
        (
            r"\b(?:q(?P<q>[1-4])|(?P<ord>first|second|third|fourth|1st|2nd|3rd|4th)\s+quarter)"
            r"(?:\s*(?:of\s+)?(?P<yr>20\d\d))?\b",
            quarter,
        ),
        (rf"\b(?P<mon>{_MONTH_RE})\b\.?\s*(?:of\s+)?(?P<yr>20\d\d)?\b", month_year),
        (r"\b(?P<yr>20\d\d)\b", year),
        (r"\ball[\s-]time\b|\bever\b|\boverall\b|\bin total\b|\bto date\b", all_time),
    ]
    for pattern, fn in rules:
        m = re.search(pattern, text)
        if not m:
            continue
        if fn is None:  # year/quarter/month-to-date
            u = (m["u"] or m["u2"] or "y")[0]
            unit_name = {"y": "year", "q": "quarter", "m": "month"}[u]
            start = {"month": _month_start(as_of), "quarter": _quarter_start(as_of), "year": date(as_of.year, 1, 1)}[
                unit_name
            ]
            tr = TimeRange(start, end_all, m[0].strip())
        elif fn is since and m["yr2"]:
            tr = TimeRange(date(int(m["yr2"]), 1, 1), end_all, m[0].strip())
        elif fn is month_year and m["mon"] == "may" and not m["yr"] and not re.search(r"\bin\s+may\b", text):
            continue  # "may" is usually the verb
        elif fn is month_year and m["mon"] in ("mar", "jun", "dec", "sep", "jan") and not m["yr"]:
            continue  # short forms without a year are too ambiguous ("jan" could be a name)
        else:
            tr = fn(m)  # type: ignore[operator]
        rest = (text[: m.start()] + " " + text[m.end() :]).strip()
        return tr, rest
    return None, text
