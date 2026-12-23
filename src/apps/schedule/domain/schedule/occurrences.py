"""The windows a schedule opens, as naive local date-times.

This is the reference for the rules the apps implement (the scheduling model proposal, sections 5 and 6):

- A window opens on day D at time_from and closes length_days days later at time_to.
- DAILY opens every `interval` days counted from start_date. WEEKLY and WEEKDAYS open on their weekdays, in every
  `interval`-th Monday-start week counted from the week holding start_date. MONTHLY opens on selected_date's day of
  the month, clamped to the month's last day. ONCE opens on selected_date.
- A window must open inside the availability period (start_date to the end of end_date) and is cut at its end.
- With access before the start, a window can be started from 00:00 of the day it opens; its identity stays the
  instant it opens. An always-available event with a start date then opens at 00:00 of it instead of at time_from.
- Windows that overlap are continuously available. Windows that only touch stay apart.

Everything is wall-clock arithmetic on naive values, as the apps read times on the participant's own clock, so the
result never depends on a time zone.
"""

import calendar
import dataclasses
import datetime
from typing import Any

from apps.schedule.domain.constants import AvailabilityType, PeriodicityType
from apps.schedule.domain.schedule.base import WORKING_DAYS

# How far before a range to look for a window that opened earlier and is still open: the longest window, plus a
# day for the time of day, plus a month so MONTHLY's clamp is found from the month before.
_LOOKBACK_DAYS = 30 + 1 + 31


@dataclasses.dataclass(frozen=True)
class Rule:
    availability_type: AvailabilityType
    periodicity: PeriodicityType
    time_from: datetime.time
    time_to: datetime.time
    start_date: datetime.date | None = None
    end_date: datetime.date | None = None
    selected_date: datetime.date | None = None
    weekdays: tuple[int, ...] | None = None
    interval: int = 1
    length_days: int | None = None
    access_before: bool = False

    @classmethod
    def from_dto(cls, availability: dict[str, Any], selected_date: str | None, availability_type: str) -> "Rule":
        """A rule from the fields the apps receive: ScheduleEventDto.availability, selectedDate, availabilityType."""

        def day(value: str | None) -> datetime.date | None:
            return datetime.date.fromisoformat(value) if value else None

        def clock(value: dict[str, int] | None) -> datetime.time:
            return datetime.time(value["hours"], value["minutes"]) if value else datetime.time(0, 0)

        weekdays = availability.get("weekdays")
        return cls(
            availability_type=AvailabilityType(availability_type),
            periodicity=PeriodicityType(availability["periodicityType"]),
            time_from=clock(availability.get("timeFrom")),
            time_to=clock(availability.get("timeTo")),
            start_date=day(availability.get("startDate")),
            end_date=day(availability.get("endDate")),
            selected_date=day(selected_date),
            weekdays=tuple(weekdays) if weekdays is not None else None,
            interval=availability.get("interval", 1),
            length_days=availability.get("lengthDays"),
            access_before=bool(availability.get("allowAccessBeforeFromTime")),
        )

    @property
    def effective_length_days(self) -> int:
        if self.length_days is not None:
            return self.length_days
        return 1 if self.time_to < self.time_from else 0

    @property
    def effective_weekdays(self) -> tuple[int, ...]:
        if self.weekdays is not None:
            return tuple(sorted(set(self.weekdays)))
        if self.periodicity == PeriodicityType.WEEKDAYS:
            return tuple(WORKING_DAYS)
        if self.selected_date:
            return (self.selected_date.isoweekday(),)
        return ()


Span = tuple[datetime.datetime | None, datetime.datetime | None]


@dataclasses.dataclass(frozen=True)
class Expansion:
    # One per window, whole: cut only at the period's end. The open instant is the window's identity.
    occurrences: list[tuple[datetime.datetime, datetime.datetime]]
    # When the activity can be started: occurrences, from 00:00 with access before the start, merged where they
    # overlap. None is an unbounded end (an always-available event with no dates).
    windows: list[Span]


def add_days(day: datetime.date, days: int) -> datetime.date:
    """day + days, held at the calendar's first and last day: an end date of 9999-12-31 is a way to write "no end"."""
    try:
        return day + datetime.timedelta(days=days)
    except OverflowError:
        return datetime.date.max if days > 0 else datetime.date.min


def monday(day: datetime.date) -> datetime.date:
    return day - datetime.timedelta(days=day.isoweekday() - 1)


def _monthly_day(selected: datetime.date, year: int, month: int) -> datetime.date:
    """selected's day of the month in year-month, clamped to the month's last day (the apps' addMonths)."""
    last = calendar.monthrange(year, month)[1]
    return datetime.date(year, month, min(selected.day, last))


def _opens_on(rule: Rule, day: datetime.date) -> bool:
    if rule.periodicity == PeriodicityType.ONCE:
        return day == rule.selected_date
    if rule.periodicity == PeriodicityType.DAILY:
        return rule.start_date is None or (day - rule.start_date).days % rule.interval == 0
    if rule.periodicity in (PeriodicityType.WEEKLY, PeriodicityType.WEEKDAYS):
        if day.isoweekday() not in rule.effective_weekdays:
            return False
        if rule.start_date is None:
            return True
        return ((monday(day) - monday(rule.start_date)).days // 7) % rule.interval == 0
    if rule.periodicity == PeriodicityType.MONTHLY:
        selected = rule.selected_date
        return selected is not None and day >= selected and day == _monthly_day(selected, day.year, day.month)
    return False


def _merge(spans: list[Span]) -> list[Span]:
    def key(span: Span) -> datetime.datetime:
        return span[0] or datetime.datetime.min

    merged: list[Span] = []
    for start, end in sorted(spans, key=key):
        if merged:
            last_start, last_end = merged[-1]
            # Strict overlap only: windows that touch stay apart.
            if last_end is None or (start is not None and start < last_end):
                if last_end is not None and (end is None or end > last_end):
                    merged[-1] = (last_start, end)
                continue
        merged.append((start, end))
    return merged


def expand(rule: Rule, range_from: datetime.datetime, range_to: datetime.datetime) -> Expansion:
    """The occurrences and windows of `rule` that overlap [range_from, range_to)."""
    period_start = datetime.datetime.combine(rule.start_date, datetime.time()) if rule.start_date else None
    period_end = datetime.datetime.combine(add_days(rule.end_date, 1), datetime.time()) if rule.end_date else None

    if rule.availability_type == AvailabilityType.ALWAYS_AVAILABLE or rule.periodicity == PeriodicityType.ALWAYS:
        opens_at = datetime.time() if rule.access_before else rule.time_from
        opens = datetime.datetime.combine(rule.start_date, opens_at) if rule.start_date else None
        overlaps = (period_end is None or period_end > range_from) and (opens is None or opens < range_to)
        return Expansion(occurrences=[], windows=[(opens, period_end)] if overlaps else [])

    length = rule.effective_length_days
    occurrences: list[tuple[datetime.datetime, datetime.datetime]] = []
    windows: list[Span] = []
    day = add_days(range_from.date(), -_LOOKBACK_DAYS)
    last = add_days(range_to.date(), 1)
    while day < last:
        in_period = (rule.start_date is None or day >= rule.start_date) and (
            rule.end_date is None or day <= rule.end_date
        )
        if in_period and _opens_on(rule, day):
            opens = datetime.datetime.combine(day, rule.time_from)
            closes = datetime.datetime.combine(add_days(day, length), rule.time_to)
            if period_end is not None:
                closes = min(closes, period_end)
            if closes > opens and closes > range_from:
                starts = datetime.datetime.combine(day, datetime.time()) if rule.access_before else opens
                if period_start is not None:
                    starts = max(starts, period_start)
                if opens < range_to:
                    occurrences.append((opens, closes))
                if starts < range_to:
                    windows.append((starts, closes))
        day += datetime.timedelta(days=1)
    return Expansion(occurrences=occurrences, windows=_merge(windows))


def is_open(expansion: Expansion, at: datetime.datetime) -> bool:
    return any((start is None or start <= at) and (end is None or at < end) for start, end in expansion.windows)
