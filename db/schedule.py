"""Repeating dates for obligations: a small, strict subset of iCalendar RRULE.

Supported (anything else is rejected):

    FREQ=MONTHLY;BYMONTHDAY=1             the 1st of every month
    FREQ=MONTHLY;BYMONTHDAY=-1            the last day of every month
    FREQ=MONTHLY;INTERVAL=6;BYMONTHDAY=15 every 6 months on the 15th
    FREQ=WEEKLY;INTERVAL=2                every 2 weeks, on the anchor's weekday

A month day past the end of a short month means that month's last day (rent
"on the 31st" is due Feb 28), which is what people mean.

Occurrences are counted from an *anchor*: the last date the thing actually
happened (or, for a new manual entry, its first date). Only dates after the
anchor are produced, so a bill already paid this month isn't counted again.
"""

from __future__ import annotations

import calendar
import datetime as dt
from collections.abc import Iterator
from dataclasses import dataclass

MAX_INTERVAL = {"MONTHLY": 12, "WEEKLY": 8}


class ScheduleError(ValueError):
    """Not a supported RRULE."""


@dataclass(frozen=True)
class Rule:
    """A parsed rule."""

    freq: str  # MONTHLY | WEEKLY
    interval: int = 1
    month_day: int | None = None  # MONTHLY only: 1..31, or -1 = last day

    def __str__(self) -> str:
        parts = [f"FREQ={self.freq}"]
        if self.interval != 1:
            parts.append(f"INTERVAL={self.interval}")
        if self.month_day is not None:
            parts.append(f"BYMONTHDAY={self.month_day}")
        return ";".join(parts)


def monthly(day: int, interval: int = 1) -> Rule:
    return parse(str(Rule("MONTHLY", interval, day)))


def weekly(interval: int = 1) -> Rule:
    return parse(str(Rule("WEEKLY", interval)))


def parse(text: str) -> Rule:
    """Parse and validate. Raises ScheduleError."""
    fields: dict[str, str] = {}
    for part in text.strip().upper().removeprefix("RRULE:").split(";"):
        key, sep, value = part.partition("=")
        if not sep or key in fields:
            raise ScheduleError(f"bad RRULE part {part!r}")
        fields[key] = value
    freq = fields.pop("FREQ", "")
    if freq not in MAX_INTERVAL:
        raise ScheduleError("FREQ must be MONTHLY or WEEKLY")
    try:
        interval = int(fields.pop("INTERVAL", "1"))
        day = int(fields.pop("BYMONTHDAY")) if "BYMONTHDAY" in fields else None
    except ValueError:
        raise ScheduleError("INTERVAL and BYMONTHDAY must be numbers") from None
    if fields:
        raise ScheduleError(f"unsupported RRULE parts: {', '.join(sorted(fields))}")
    if not 1 <= interval <= MAX_INTERVAL[freq]:
        raise ScheduleError(f"INTERVAL must be 1-{MAX_INTERVAL[freq]} for {freq}")
    if freq == "MONTHLY":
        if day is None or not (1 <= day <= 31 or day == -1):
            raise ScheduleError("MONTHLY needs BYMONTHDAY between 1 and 31, or -1 (last day)")
    elif day is not None:
        raise ScheduleError("BYMONTHDAY only goes with MONTHLY")
    return Rule(freq, interval, day)


def _day_in(year: int, month: int, day: int) -> dt.date:
    last = calendar.monthrange(year, month)[1]
    return dt.date(year, month, last if day == -1 else min(day, last))


def _iter(rule: Rule, anchor: dt.date) -> Iterator[dt.date]:
    """Dates after ``anchor``, in order, forever."""
    if rule.freq == "WEEKLY":
        step = dt.timedelta(weeks=rule.interval)
        current = anchor + step
        while True:
            yield current
            current += step
    assert rule.month_day is not None  # noqa: S101 (parse guarantees it)
    index = anchor.year * 12 + anchor.month - 1
    while True:
        day = _day_in(index // 12, index % 12 + 1, rule.month_day)
        if day > anchor:
            yield day
        index += rule.interval


def occurrences(rule: Rule, anchor: dt.date, start: dt.date, end: dt.date) -> list[dt.date]:
    """Dates after ``anchor`` that fall within [start, end]."""
    out = []
    for day in _iter(rule, anchor):
        if day > end:
            break
        if day >= start:
            out.append(day)
    return out


def _ordinal(n: int) -> str:
    suffix = "th" if 11 <= n % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def describe(rule: Rule, anchor: dt.date | None = None) -> str:
    """Plain words, e.g. 'monthly on the 28th', 'every 2 weeks (Fridays)'."""
    if rule.freq == "WEEKLY":
        every = "weekly" if rule.interval == 1 else f"every {rule.interval} weeks"
        return f"{every} ({anchor:%A}s)" if anchor else every
    assert rule.month_day is not None  # noqa: S101
    day = "the last day" if rule.month_day == -1 else f"the {_ordinal(rule.month_day)}"
    every = "monthly" if rule.interval == 1 else f"every {rule.interval} months"
    return f"{every} on {day}"
