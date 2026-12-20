"""What an app too old to read weekdays, interval and lengthDays gets instead of a schedule it would misread.

Those apps drop fields they don't know and read the rest the old way, so a 5-day window would show as one day and
"every 2 weeks" as every week, with no error. Below the configured app version, such a schedule is sent as a ONCE
event for its current or next window, with the real event id so answers still belong to it. That is exact for a
window of up to 24 hours. A longer one is cut to the day it opens, which errs toward less availability, not more.
The app shows the following window only after it fetches schedules again.
"""

import datetime
import re
import zoneinfo

from apps.schedule.domain.constants import PeriodicityType
from apps.schedule.domain.schedule.occurrences import Rule, expand
from apps.schedule.domain.schedule.public import EventAvailabilityDto, HourMinute, ScheduleEventDto

_DAY = datetime.timedelta(days=1)
_SEARCH_AHEAD = datetime.timedelta(days=400)


def parse_version(value: str | None) -> tuple[int, ...] | None:
    """'2.0.1' as (2, 0, 1); anything without a leading dotted number is None."""
    match = re.match(r"\s*(\d+(?:\.\d+)*)", value or "")
    return tuple(int(part) for part in match.group(1).split(".")) if match else None


def needs_old_shape(app_version: str | None, min_version: str | None) -> bool:
    """Whether a client must get the old shape. No threshold set, or no readable version sent (the web app sends
    none and always runs the latest build), means no."""
    threshold, version = parse_version(min_version), parse_version(app_version)
    return threshold is not None and version is not None and version < threshold


def is_extended(availability: EventAvailabilityDto) -> bool:
    """A schedule the old fields can't describe."""
    weekly_set = availability.periodicityType == PeriodicityType.WEEKLY and len(availability.weekdays or []) > 1
    return availability.interval > 1 or weekly_set or (availability.lengthDays or 0) > 1


def local_now(time_zone: str | None) -> datetime.datetime:
    """The participant's wall clock, from the X-Timezone header; UTC when it isn't sent."""
    zone = zoneinfo.ZoneInfo(time_zone) if time_zone else datetime.UTC
    return datetime.datetime.now(zone).replace(tzinfo=None)


def old_shape(dto: ScheduleEventDto, now: datetime.datetime) -> ScheduleEventDto:
    """dto as a ONCE event for its current or next window, if the old fields can't describe it; else unchanged."""
    availability = dto.availability
    if not is_extended(availability):
        return dto

    def iso(day: datetime.date | None) -> str | None:
        return day.isoformat() if day else None

    rule = Rule.from_dto(
        {
            **availability.model_dump(exclude={"startDate", "endDate"}),
            "startDate": iso(availability.startDate),
            "endDate": iso(availability.endDate),
        },
        iso(dto.selectedDate),
        dto.availabilityType,
    )
    occurrences = expand(rule, now - _DAY, now + _SEARCH_AHEAD).occurrences
    upcoming = next(((opens, closes) for opens, closes in occurrences if closes > now), None)
    if upcoming is None:
        # Nothing left to open: a window on a day already past, which the old app never opens.
        opens = datetime.datetime.combine(now.date() - 2 * _DAY, rule.time_from)
        upcoming = (opens, opens + datetime.timedelta(hours=1))
    opens, closes = upcoming
    if closes - opens > _DAY:
        closes = datetime.datetime.combine(opens.date(), datetime.time(23, 59))
    elif closes - opens == _DAY:
        # The old fields can't hold equal times: a minute short of 24 hours.
        closes -= datetime.timedelta(minutes=1)

    return dto.model_copy(
        update={
            "selectedDate": opens.date(),
            "availability": availability.model_copy(
                update={
                    "periodicityType": PeriodicityType.ONCE,
                    "timeFrom": HourMinute(hours=opens.hour, minutes=opens.minute),
                    "timeTo": HourMinute(hours=closes.hour, minutes=closes.minute),
                    "startDate": None,
                    "endDate": None,
                    "weekdays": None,
                    "interval": 1,
                    "lengthDays": (closes.date() - opens.date()).days,
                }
            ),
        }
    )
