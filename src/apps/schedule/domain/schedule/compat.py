"""What an app too old to read weekdays, interval and lengthDays gets instead of a schedule it would misread.

Those apps drop fields they don't know and read the rest the old way, so a 5-day window would show as one day and
"every 2 weeks" as every week, with no error. Below the configured app version, such a schedule is sent in a shape the
old fields can hold, with the real event id so answers still belong to it:

- A window of 24 hours or more closes a minute short of 24 hours after it opens (an all-day window at 23:59, as all-day
  schedules always have), and the event keeps its repeat.
- A repeat the old fields can't hold (every N, several weekdays) becomes a ONCE event for its current or next window.
  The app shows the following window only after it fetches schedules again.

Both err toward less availability, never more: what is sent always lies inside a real window.
"""

import datetime
import re

from dateutil import tz

from apps.schedule.domain.constants import PeriodicityType
from apps.schedule.domain.schedule.base import lasts_a_day
from apps.schedule.domain.schedule.occurrences import Rule, add_days, expand, monday
from apps.schedule.domain.schedule.public import EventAvailabilityDto, HourMinute, ScheduleEventDto

_DAY = datetime.timedelta(days=1)
_LONGEST_OLD_WINDOW = _DAY - datetime.timedelta(minutes=1)


def parse_version(value: str | None) -> tuple[int, ...] | None:
    """'2.0.1' as (2, 0, 1); anything without a leading dotted number is None. Trailing zeros don't count, so '2.1'
    is '2.1.0'. A suffix doesn't either: '2.1.0-beta' reads the same fields 2.1.0 does."""
    match = re.match(r"\s*(\d+(?:\.\d+)*)", value or "")
    if not match:
        return None
    parts = [int(part) for part in match.group(1).split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def needs_old_shape(app_version: str | None, min_version: str | None) -> bool:
    """Whether a client must get the old shape. No threshold set, or no readable version sent (the web app sends
    none and always runs the latest build), means no."""
    threshold, version = parse_version(min_version), parse_version(app_version)
    return threshold is not None and version is not None and version < threshold


def local_now(time_zone: str | None) -> datetime.datetime:
    """The participant's wall clock, from the X-Timezone header; UTC when it isn't sent. Read with the parser that
    validates the header (get_local_tz), which takes offsets like GMT+5 that zoneinfo doesn't."""
    zone = (tz.gettz(time_zone) if time_zone else None) or datetime.UTC
    return datetime.datetime.now(zone).replace(tzinfo=None)


def _hour_minute(value: datetime.time) -> HourMinute:
    return HourMinute(hours=value.hour, minutes=value.minute)


def _rule(dto: ScheduleEventDto) -> Rule:
    def iso(day: datetime.date | None) -> str | None:
        return day.isoformat() if day else None

    availability = dto.availability
    return Rule.from_dto(
        {
            **availability.model_dump(exclude={"startDate", "endDate"}),
            "startDate": iso(availability.startDate),
            "endDate": iso(availability.endDate),
        },
        iso(dto.selectedDate),
        dto.availabilityType,
    )


def _current_or_next_window(rule: Rule, now: datetime.datetime) -> tuple[datetime.datetime, datetime.datetime] | None:
    """The first window still to close, as long as the old app can show it: a long window already past its shortened
    close gives way to the one after it."""
    # Only an opening from yesterday on can still be open. So start at the repeat (a day, or a week from Monday) that
    # holds yesterday, or the start date if that is later. That one and the next can both be over; the third can't.
    yesterday = add_days(now.date(), -1)
    first = rule.start_date or yesterday
    if rule.periodicity == PeriodicityType.DAILY:
        width = 1
    else:
        first, width = monday(first), 7
    step = width * rule.interval
    current = (max(yesterday, first) - first).days // step
    for repeat in range(current, current + 3):
        begins = add_days(first, repeat * step)
        midnights = (datetime.datetime.combine(day, datetime.time()) for day in (begins, add_days(begins, width)))
        for opens, closes in expand(rule, *midnights).occurrences:
            if closes - opens > _LONGEST_OLD_WINDOW:
                closes = opens + _LONGEST_OLD_WINDOW
            if closes > now:
                return opens, closes
    return None


def _as_next_window(dto: ScheduleEventDto, now: datetime.datetime) -> ScheduleEventDto:
    rule = _rule(dto)
    window = _current_or_next_window(rule, now)
    if window is None:
        # Nothing left to open: a window on a day already past, which the old app never opens.
        opens = datetime.datetime.combine(now.date() - 2 * _DAY, rule.time_from)
        window = (opens, opens + datetime.timedelta(hours=1))
    opens, closes = window
    return _update(
        dto,
        selectedDate=opens.date(),
        periodicityType=PeriodicityType.ONCE,
        timeTo=_hour_minute(closes.time()),
        startDate=None,
        endDate=None,
        weekdays=None,
        interval=1,
        lengthDays=(closes.date() - opens.date()).days,
    )


def _update(dto: ScheduleEventDto, selectedDate: datetime.date | None, **availability) -> ScheduleEventDto:
    return dto.model_copy(
        update={"selectedDate": selectedDate, "availability": dto.availability.model_copy(update=availability)}
    )


def _several_weekdays(availability: EventAvailabilityDto) -> bool:
    return availability.periodicityType == PeriodicityType.WEEKLY and len(set(availability.weekdays or [])) > 1


def old_shape(dto: ScheduleEventDto, now: datetime.datetime) -> ScheduleEventDto:
    """dto in a shape the old fields can hold; unchanged if they already can."""
    availability = dto.availability
    if availability.interval > 1 or _several_weekdays(availability):
        return _as_next_window(dto, now)

    if availability.periodicityType == PeriodicityType.WEEKLY and availability.weekdays and dto.selectedDate:
        # The old app repeats on selectedDate's weekday, so it must be the one in weekdays.
        days_ahead = (availability.weekdays[0] - dto.selectedDate.isoweekday()) % 7
        if days_ahead:
            dto = _update(dto, selectedDate=add_days(dto.selectedDate, days_ahead))

    rule = _rule(dto)
    if lasts_a_day(rule.time_from, rule.time_to, rule.length_days):
        closes = datetime.datetime.combine(datetime.date.min, rule.time_from) + _LONGEST_OLD_WINDOW
        dto = _update(
            dto,
            selectedDate=dto.selectedDate,
            timeTo=_hour_minute(closes.time()),
            lengthDays=(closes.date() - datetime.date.min).days,
        )
    return dto
