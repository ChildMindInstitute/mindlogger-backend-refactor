"""Shared test cases for the apps' schedule logic, generated from the reference expander.

Each case carries the event as the apps receive it (ScheduleEventDto.availability, selectedDate, availabilityType),
the occurrences and windows that overlap a range, and point checks. The app and web test suites read the generated
file and assert the same answers, so the three implementations can't drift apart.

Regenerate after changing a rule or a case:

    PYTHONPATH=src uv run python -m apps.schedule.domain.schedule.vectors > docs/schedule-vectors.json
"""

import datetime
import json
import sys
from typing import Any

from apps.schedule.domain.schedule.occurrences import Rule, expand, is_open

VERSION = 1
# Only the probes in cases tagged "dst" depend on the zone they're evaluated in; the apps run those under this zone.
PROBE_TIME_ZONE = "America/New_York"


def _hm(value: str | None) -> dict[str, int] | None:
    if value is None:
        return None
    hours, minutes = value.split(":")
    return {"hours": int(hours), "minutes": int(minutes)}


def _event(
    periodicity: str,
    time_from: str | None,
    time_to: str | None,
    *,
    start: str | None = None,
    end: str | None = None,
    selected: str | None = None,
    weekdays: list[int] | None = None,
    interval: int = 1,
    length_days: int | None = None,
    access_before: bool = False,
) -> dict[str, Any]:
    always = periodicity == "ALWAYS"
    return {
        "availabilityType": "AlwaysAvailable" if always else "ScheduledAccess",
        "selectedDate": selected,
        "availability": {
            "periodicityType": periodicity,
            "timeFrom": _hm(time_from),
            "timeTo": _hm(time_to),
            "allowAccessBeforeFromTime": access_before,
            "oneTimeCompletion": False if always else None,
            "startDate": start,
            "endDate": end,
            "weekdays": weekdays,
            "interval": interval,
            "lengthDays": length_days,
        },
    }


# name, tags, event, range (from, to), probe instants
CASES: list[tuple[str, list[str], dict[str, Any], tuple[str, str], list[str]]] = [
    (
        "once same-day",
        ["once"],
        _event("ONCE", "09:00", "17:00", selected="2026-12-21", length_days=0),
        ("2026-12-01T00:00", "2027-01-01T00:00"),
        ["2026-12-21T08:59", "2026-12-21T09:00", "2026-12-21T16:59", "2026-12-21T17:00"],
    ),
    (
        "once multi-day",
        ["once", "multi-day"],
        _event("ONCE", "09:00", "17:00", selected="2026-12-01", length_days=4),
        ("2026-11-15T00:00", "2026-12-15T00:00"),
        ["2026-12-01T08:59", "2026-12-03T03:00", "2026-12-05T16:59", "2026-12-05T17:00"],
    ),
    (
        "once all-day multi-day",
        ["once", "multi-day", "all-day"],
        _event("ONCE", "00:00", "00:00", selected="2026-12-01", length_days=5),
        ("2026-11-15T00:00", "2026-12-15T00:00"),
        ["2026-11-30T23:59", "2026-12-01T00:00", "2026-12-05T23:59", "2026-12-06T00:00"],
    ),
    (
        "always available-from",
        ["always", "available-from"],
        _event("ALWAYS", "09:00", None, start="2026-12-01"),
        ("2026-11-15T00:00", "2026-12-15T00:00"),
        ["2026-12-01T08:59", "2026-12-01T09:00", "2026-12-14T23:59"],
    ),
    (
        "always with dates",
        ["always", "end-date-clip"],
        _event("ALWAYS", "00:00", "17:00", start="2026-12-01", end="2026-12-05"),
        ("2026-11-15T00:00", "2026-12-15T00:00"),
        ["2026-11-30T23:59", "2026-12-01T00:00", "2026-12-05T17:00", "2026-12-05T23:59", "2026-12-06T00:00"],
    ),
    (
        "daily same-day",
        ["daily"],
        _event("DAILY", "09:00", "17:00", start="2026-12-01", end="2026-12-10", length_days=0),
        ("2026-11-28T00:00", "2026-12-15T00:00"),
        ["2026-11-30T12:00", "2026-12-01T12:00", "2026-12-10T12:00", "2026-12-10T17:00", "2026-12-11T12:00"],
    ),
    (
        "daily overnight clipped at end date",
        ["daily", "cross-midnight", "end-date-clip"],
        _event("DAILY", "22:00", "06:00", start="2026-12-01", end="2026-12-05", length_days=1),
        ("2026-11-28T00:00", "2026-12-10T00:00"),
        ["2026-12-01T21:59", "2026-12-02T05:59", "2026-12-05T23:59", "2026-12-06T00:00", "2026-12-06T05:00"],
    ),
    (
        "daily with access before start",
        ["daily", "access-before"],
        _event("DAILY", "09:00", "17:00", start="2026-12-01", end="2026-12-03", length_days=0, access_before=True),
        ("2026-11-28T00:00", "2026-12-06T00:00"),
        ["2026-12-01T00:00", "2026-12-01T07:00", "2026-12-01T17:00", "2026-12-01T18:00"],
    ),
    (
        "overnight with access before start",
        ["daily", "cross-midnight", "access-before"],
        _event("DAILY", "22:00", "06:00", start="2026-12-01", end="2026-12-02", length_days=1, access_before=True),
        ("2026-11-28T00:00", "2026-12-06T00:00"),
        ["2026-11-30T23:59", "2026-12-01T12:00", "2026-12-02T05:59", "2026-12-02T12:00", "2026-12-03T00:00"],
    ),
    (
        "legacy weekly",
        ["weekly", "legacy"],
        _event("WEEKLY", "08:00", "10:00", start="2026-12-01", selected="2026-12-02", weekdays=[3], length_days=0),
        ("2026-12-01T00:00", "2027-01-01T00:00"),
        ["2026-12-02T09:00", "2026-12-03T09:00", "2026-12-09T09:00"],
    ),
    (
        "weekly Mon and Thu",
        ["weekly", "weekday-set"],
        _event("WEEKLY", "08:00", "10:00", start="2026-12-01", selected="2026-12-03", weekdays=[1, 4], length_days=0),
        ("2026-12-01T00:00", "2026-12-22T00:00"),
        ["2026-12-03T09:00", "2026-12-07T09:00", "2026-12-08T09:00"],
    ),
    (
        "every 2 weeks Sat and Mon",
        ["weekly", "weekday-set", "interval", "week-start"],
        _event(
            "WEEKLY",
            "09:00",
            "10:00",
            start="2026-12-02",
            selected="2026-12-05",
            weekdays=[1, 6],
            interval=2,
            length_days=0,
        ),
        ("2026-11-30T00:00", "2027-01-11T00:00"),
        ["2026-11-30T09:30", "2026-12-05T09:30", "2026-12-07T09:30", "2026-12-12T09:30", "2026-12-14T09:30"],
    ),
    (
        "every 3 days across Jan 1",
        ["daily", "interval", "year-boundary"],
        _event("DAILY", "09:00", "10:00", start="2026-12-26", interval=3, length_days=0),
        ("2026-12-26T00:00", "2027-01-10T00:00"),
        ["2026-12-29T09:30", "2026-12-30T09:30", "2027-01-01T09:30", "2027-01-02T09:30", "2027-01-04T09:30"],
    ),
    (
        "monthly 31st across Feb and Apr",
        ["monthly", "clamp"],
        _event("MONTHLY", "09:00", "10:00", selected="2026-01-31", length_days=0),
        ("2026-01-01T00:00", "2026-06-01T00:00"),
        ["2026-02-28T09:30", "2026-03-01T09:30", "2026-03-31T09:30", "2026-04-30T09:30"],
    ),
    (
        "legacy WEEKDAYS",
        ["weekdays", "legacy"],
        _event("WEEKDAYS", "08:00", "10:00", start="2026-12-01", weekdays=[1, 2, 3, 4, 5], length_days=0),
        ("2026-12-01T00:00", "2026-12-15T00:00"),
        ["2026-12-04T09:00", "2026-12-05T09:00", "2026-12-06T09:00", "2026-12-07T09:00"],
    ),
    (
        "24 hours, 09:00 to 09:00 next day",
        ["daily", "24h"],
        _event("DAILY", "09:00", "09:00", start="2026-12-01", end="2026-12-03", length_days=1),
        ("2026-11-28T00:00", "2026-12-06T00:00"),
        ["2026-12-01T08:59", "2026-12-01T09:00", "2026-12-02T08:59", "2026-12-02T09:00", "2026-12-04T00:00"],
    ),
    (
        "all day",
        ["daily", "all-day"],
        _event("DAILY", "00:00", "00:00", start="2026-12-01", end="2026-12-03", length_days=1),
        ("2026-11-28T00:00", "2026-12-06T00:00"),
        ["2026-11-30T23:59", "2026-12-01T00:00", "2026-12-01T23:59", "2026-12-03T23:59", "2026-12-04T00:00"],
    ),
    (
        "weekly Mon 07:30 to Wed 08:00",
        ["weekly", "multi-day"],
        _event("WEEKLY", "07:30", "08:00", start="2026-12-01", selected="2026-12-07", weekdays=[1], length_days=2),
        ("2026-12-01T00:00", "2026-12-29T00:00"),
        ["2026-12-07T07:29", "2026-12-08T12:00", "2026-12-09T07:59", "2026-12-09T08:00", "2026-12-10T12:00"],
    ),
    (
        "overlapping windows stay open",
        ["daily", "multi-day", "overlap"],
        _event("DAILY", "09:00", "09:00", start="2026-12-01", end="2026-12-04", length_days=2),
        ("2026-11-28T00:00", "2026-12-10T00:00"),
        ["2026-12-01T08:59", "2026-12-02T09:00", "2026-12-04T23:59", "2026-12-05T00:00"],
    ),
    (
        "Sunday only",
        ["weekly", "sunday"],
        _event("WEEKLY", "10:00", "12:00", start="2026-12-01", selected="2026-12-06", weekdays=[7], length_days=0),
        ("2026-12-01T00:00", "2026-12-21T00:00"),
        ["2026-12-05T11:00", "2026-12-06T11:00", "2026-12-07T11:00", "2026-12-13T11:00"],
    ),
    (
        "window across spring-forward",
        ["daily", "cross-midnight", "dst"],
        _event("DAILY", "22:00", "06:00", start="2026-03-07", end="2026-03-08", length_days=1),
        ("2026-03-06T00:00", "2026-03-10T00:00"),
        ["2026-03-08T01:30", "2026-03-08T05:59", "2026-03-08T06:00", "2026-03-08T23:00"],
    ),
    (
        "window across fall-back",
        ["daily", "cross-midnight", "dst"],
        _event("DAILY", "22:00", "06:00", start="2026-10-31", end="2026-11-01", length_days=1),
        ("2026-10-30T00:00", "2026-11-03T00:00"),
        ["2026-11-01T01:30", "2026-11-01T05:59", "2026-11-01T06:00", "2026-11-01T23:00"],
    ),
    (
        "opens inside the skipped hour",
        ["daily", "dst", "dst-gap"],
        _event("DAILY", "02:30", "05:00", start="2026-03-07", end="2026-03-09", length_days=0),
        ("2026-03-06T00:00", "2026-03-11T00:00"),
        ["2026-03-07T02:30", "2026-03-08T03:30", "2026-03-08T05:00", "2026-03-09T02:30"],
    ),
    (
        # A 5-day window read on its third day: it opened before the range and is still open.
        "once multi-day, read on day 3",
        ["once", "multi-day"],
        _event("ONCE", "09:00", "17:00", selected="2026-12-01", length_days=4),
        ("2026-12-03T00:00", "2026-12-18T00:00"),
        ["2026-12-03T00:00", "2026-12-03T12:00", "2026-12-05T16:59", "2026-12-05T17:00"],
    ),
    (
        # Sunday is the last day of the start date's Monday week, so that week is on. Counted in weeks that start on
        # Sunday it would open on the 13th and the 27th instead.
        "every 2 weeks on Sunday, from a Wednesday",
        ["weekly", "interval", "week-start"],
        _event(
            "WEEKLY",
            "09:00",
            "17:00",
            start="2026-12-02",
            selected="2026-12-06",
            weekdays=[7],
            interval=2,
            length_days=0,
        ),
        ("2026-11-30T00:00", "2027-01-11T00:00"),
        ["2026-12-06T12:00", "2026-12-13T12:00", "2026-12-20T12:00"],
    ),
    (
        "always available-from with access before start",
        ["always", "access-before"],
        _event("ALWAYS", "09:00", None, start="2026-12-01", access_before=True),
        ("2026-11-15T00:00", "2026-12-15T00:00"),
        ["2026-11-30T23:59", "2026-12-01T00:00", "2026-12-01T08:00", "2026-12-01T09:00"],
    ),
    (
        "legacy equal times never open",
        ["daily", "legacy"],
        _event("DAILY", "09:00", "09:00", start="2026-12-01", end="2026-12-03", length_days=0),
        ("2026-11-28T00:00", "2026-12-06T00:00"),
        ["2026-12-01T09:00", "2026-12-02T12:00"],
    ),
]


def _fmt(value: datetime.datetime | None) -> str | None:
    return value.strftime("%Y-%m-%dT%H:%M") if value else None


def build() -> dict[str, Any]:
    cases = []
    for name, tags, event, (range_from, range_to), probes in CASES:
        rule = Rule.from_dto(event["availability"], event["selectedDate"], event["availabilityType"])
        expansion = expand(rule, datetime.datetime.fromisoformat(range_from), datetime.datetime.fromisoformat(range_to))
        cases.append(
            {
                "name": name,
                "tags": tags,
                "event": event,
                "range": {"from": range_from, "to": range_to},
                "occurrences": [[_fmt(opens), _fmt(closes)] for opens, closes in expansion.occurrences],
                "windows": [[_fmt(starts), _fmt(ends)] for starts, ends in expansion.windows],
                "probes": [
                    {"at": at, "open": is_open(expansion, datetime.datetime.fromisoformat(at))} for at in probes
                ],
            }
        )
    return {"version": VERSION, "weekStart": "monday", "timeZoneForProbes": PROBE_TIME_ZONE, "cases": cases}


def render() -> str:
    return json.dumps(build(), indent=2) + "\n"


if __name__ == "__main__":
    sys.stdout.write(render())
