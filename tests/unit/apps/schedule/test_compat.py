import datetime
import uuid

import pytest

from apps.schedule.domain.constants import PeriodicityType
from apps.schedule.domain.schedule import vectors
from apps.schedule.domain.schedule.base import MAX_INTERVAL
from apps.schedule.domain.schedule.compat import local_now, needs_old_shape, old_shape, parse_version
from apps.schedule.domain.schedule.internal import ScheduleEvent
from apps.schedule.domain.schedule.occurrences import Rule, expand
from apps.schedule.domain.schedule.public import ScheduleEventDto

NOW = datetime.datetime(2026, 12, 10, 12, 0)  # a Thursday


def dto(**fields) -> ScheduleEventDto:
    return ScheduleEvent(
        id=uuid.uuid4(),
        timer_type="NOT_SET",
        access_before_schedule=False,
        version="20261210-1",
        event_type="activity",
        activity_id=uuid.uuid4(),
        **fields,
    ).to_schedule_event_dto()


def window(event: ScheduleEventDto) -> tuple[str, datetime.date | None, str, str, int | None]:
    availability = event.availability
    time_from, time_to = availability.timeFrom, availability.timeTo
    assert time_from and time_to
    return (
        availability.periodicityType,
        event.selectedDate,
        f"{time_from.hours:02}:{time_from.minutes:02}",
        f"{time_to.hours:02}:{time_to.minutes:02}",
        availability.lengthDays,
    )


@pytest.mark.parametrize(
    "value, expected",
    [
        ("2.0.1", (2, 0, 1)),
        ("2.0.1 (412)", (2, 0, 1)),
        ("10", (10,)),
        ("2.1.0", (2, 1)),
        ("", None),
        (None, None),
        ("beta", None),
    ],
)
def test_parse_version(value, expected):
    assert parse_version(value) == expected


@pytest.mark.parametrize(
    "app_version, min_version, expected",
    [
        ("1.9.9", "2.1.0", True),
        ("2.0.10", "2.1.0", True),
        ("2.1.0", "2.1.0", False),
        ("2.10.0", "2.1.0", False),
        ("2.1", "2.1.0", False),
        ("2.1.0", "2.1", False),
        ("2.1.0-beta", "2.1.0", False),  # reads the same fields 2.1.0 does
        (None, "2.1.0", False),  # the web app sends no version and always runs the latest build
        ("1.0.0", None, False),  # no threshold set: the gate is off
    ],
)
def test_needs_old_shape(app_version, min_version, expected):
    assert needs_old_shape(app_version, min_version) is expected


def test_a_schedule_the_old_fields_can_describe_is_unchanged():
    event = dto(
        periodicity=PeriodicityType.DAILY,
        start_date=datetime.date(2026, 12, 1),
        start_time=datetime.time(22),
        end_time=datetime.time(6),
        length_days=1,
    )
    assert old_shape(event, NOW) == event


def test_a_window_longer_than_a_day_keeps_its_repeat_and_closes_a_minute_short_of_24_hours():
    # Monday 07:30 to Wednesday 08:00, every week.
    event = dto(
        periodicity=PeriodicityType.WEEKLY,
        start_date=datetime.date(2026, 12, 1),
        selected_date=datetime.date(2026, 12, 7),
        weekdays=[1],
        start_time=datetime.time(7, 30),
        end_time=datetime.time(8),
        length_days=2,
    )
    shaped = old_shape(event, NOW)
    assert window(shaped) == (PeriodicityType.WEEKLY, datetime.date(2026, 12, 7), "07:30", "07:29", 1)
    assert shaped.id == event.id
    assert shaped.availability.startDate == datetime.date(2026, 12, 1)


@pytest.mark.parametrize(
    "start, end, length_days, expected",
    (
        ((0, 0), (0, 0), 1, ("00:00", "23:59", 0)),  # all day, as all-day schedules always were
        ((9, 0), (9, 0), 1, ("09:00", "08:59", 1)),
        ((9, 0), (10, 0), 1, ("09:00", "08:59", 1)),
        ((23, 59), (8, 0), 3, ("23:59", "23:58", 1)),
    ),
)
def test_a_window_of_24_hours_or_more_is_never_sent_empty(start, end, length_days, expected):
    event = dto(
        periodicity=PeriodicityType.DAILY,
        start_date=datetime.date(2026, 12, 1),
        start_time=datetime.time(*start),
        end_time=datetime.time(*end),
        length_days=length_days,
    )
    assert window(old_shape(event, NOW)) == (PeriodicityType.DAILY, None, *expected)


def test_a_weekday_other_than_selected_date_s_moves_selected_date_to_it():
    event = dto(
        periodicity=PeriodicityType.WEEKLY,
        selected_date=datetime.date(2026, 12, 3),  # a Thursday
        weekdays=[1],
        start_time=datetime.time(9),
        end_time=datetime.time(10),
        length_days=0,
    )
    assert window(old_shape(event, NOW)) == (PeriodicityType.WEEKLY, datetime.date(2026, 12, 7), "09:00", "10:00", 0)


def test_every_n_days_becomes_the_next_window_and_keeps_its_overnight_end():
    event = dto(
        periodicity=PeriodicityType.DAILY,
        start_date=datetime.date(2026, 12, 1),
        start_time=datetime.time(22),
        end_time=datetime.time(6),
        length_days=1,
        interval=2,
    )
    assert window(old_shape(event, NOW)) == (PeriodicityType.ONCE, datetime.date(2026, 12, 11), "22:00", "06:00", 1)


def test_an_open_24_hour_window_is_kept_a_minute_short():
    event = dto(
        periodicity=PeriodicityType.DAILY,
        start_date=datetime.date(2026, 12, 1),
        start_time=datetime.time(9),
        end_time=datetime.time(9),
        length_days=1,
        interval=3,
    )
    assert window(old_shape(event, NOW)) == (PeriodicityType.ONCE, datetime.date(2026, 12, 10), "09:00", "08:59", 1)


def test_several_weekdays_become_the_next_of_them():
    event = dto(
        periodicity=PeriodicityType.WEEKLY,
        start_date=datetime.date(2026, 12, 1),
        selected_date=datetime.date(2026, 12, 3),
        weekdays=[1, 4],
        start_time=datetime.time(9),
        end_time=datetime.time(10),
        length_days=0,
    )
    assert window(old_shape(event, NOW)) == (PeriodicityType.ONCE, datetime.date(2026, 12, 14), "09:00", "10:00", 0)


def test_a_schedule_with_nothing_left_to_open_becomes_a_past_window():
    event = dto(
        periodicity=PeriodicityType.DAILY,
        start_date=datetime.date(2026, 12, 1),
        end_date=datetime.date(2026, 12, 5),
        start_time=datetime.time(9),
        end_time=datetime.time(10),
        length_days=0,
        interval=2,
    )
    shaped = old_shape(event, NOW)
    assert shaped.availability.periodicityType == PeriodicityType.ONCE
    assert shaped.selectedDate is not None and shaped.selectedDate < NOW.date()


@pytest.mark.parametrize(
    "periodicity, interval, expected",
    (
        (dict(periodicity=PeriodicityType.DAILY, start_date=datetime.date(2030, 1, 1)), 2, datetime.date(2030, 1, 1)),
        # The on-week began Monday Dec 7, before now; the next one is 100 weeks later.
        (
            dict(
                periodicity=PeriodicityType.WEEKLY,
                start_date=datetime.date(2026, 12, 7),
                selected_date=datetime.date(2026, 12, 7),
                weekdays=[1],
            ),
            100,
            datetime.date(2026, 12, 7) + datetime.timedelta(weeks=100),
        ),
        # Dec 8 is over and so is this morning's window, two repeats in a row; the third is the one.
        (
            dict(periodicity=PeriodicityType.DAILY, start_date=datetime.date(2026, 12, 8)),
            2,
            datetime.date(2026, 12, 12),
        ),
        # Dates at the calendar's ends, 9999-12-31 being one way to write "no end".
        (dict(periodicity=PeriodicityType.DAILY, start_date=datetime.date.min), 2, datetime.date(2026, 12, 11)),
        (dict(periodicity=PeriodicityType.DAILY, start_date=datetime.date(9999, 12, 1)), 2, datetime.date(9999, 12, 1)),
        (
            dict(
                periodicity=PeriodicityType.DAILY,
                start_date=datetime.date(2026, 12, 9),
                end_date=datetime.date.max,
            ),
            2,
            datetime.date(2026, 12, 11),
        ),
    ),
)
def test_the_next_window_is_found_however_far_ahead_it_is(periodicity, interval, expected):
    event = dto(
        **periodicity, interval=interval, start_time=datetime.time(9), end_time=datetime.time(10), length_days=0
    )
    assert window(old_shape(event, NOW)) == (PeriodicityType.ONCE, expected, "09:00", "10:00", 0)


@pytest.mark.parametrize("periodicity, weekdays", ((PeriodicityType.DAILY, None), (PeriodicityType.WEEKLY, [4])))
def test_the_largest_interval_costs_no_more_to_search(mocker, periodicity, weekdays):
    start = datetime.date(2026, 12, 3)
    event = dto(
        periodicity=periodicity,
        start_date=start,
        selected_date=start,
        weekdays=weekdays,
        interval=MAX_INTERVAL,
        start_time=datetime.time(9),
        end_time=datetime.time(10),
        length_days=0,
    )
    searched = mocker.patch("apps.schedule.domain.schedule.compat.expand", side_effect=expand)
    days = MAX_INTERVAL * (1 if periodicity == PeriodicityType.DAILY else 7)
    assert old_shape(event, NOW).selectedDate == start + datetime.timedelta(days=days)
    assert sum((until - since).days for _, since, until in (call.args for call in searched.call_args_list)) <= 21


@pytest.mark.parametrize("time_zone", (None, "America/New_York", "GMT+5", "UTC+05:00"))
def test_local_now_reads_every_time_zone_the_header_check_accepts(time_zone):
    assert local_now(time_zone).tzinfo is None


def old_reading(event: ScheduleEventDto) -> Rule:
    """The event as an app that drops weekdays, interval and lengthDays reads it."""
    availability = event.model_dump(mode="json")["availability"]
    kept = {key: value for key, value in availability.items() if key not in ("weekdays", "interval", "lengthDays")}
    return Rule.from_dto(kept, event.selectedDate.isoformat() if event.selectedDate else None, event.availabilityType)


def full_reading(event: ScheduleEventDto) -> Rule:
    return Rule.from_dto(
        event.model_dump(mode="json")["availability"],
        event.selectedDate.isoformat() if event.selectedDate else None,
        event.availabilityType,
    )


def grid() -> list[ScheduleEventDto]:
    first = datetime.date(2026, 12, 1)
    rules: list[dict] = [dict(periodicity=PeriodicityType.ONCE, selected_date=first + datetime.timedelta(days=9))]
    for end in (None, datetime.date(2026, 12, 24)):
        period = dict(start_date=first, end_date=end)
        rules += [dict(periodicity=PeriodicityType.DAILY, interval=n, **period) for n in (1, 2, 5)]
        rules += [
            dict(periodicity=PeriodicityType.WEEKLY, selected_date=first, weekdays=days, interval=n, **period)
            for days in ([2], [5], [1, 4], [6, 7])
            for n in (1, 2)
        ]
        rules.append(dict(periodicity=PeriodicityType.WEEKDAYS, **period))
        rules.append(dict(periodicity=PeriodicityType.MONTHLY, selected_date=first, **period))
    times = [(0, 0), (9, 0), (12, 0), (23, 59)]
    return [
        dto(**rule, start_time=datetime.time(*start), end_time=datetime.time(*end), length_days=length_days)
        for rule in rules
        for start in times
        for end in times
        for length_days in (0, 1, 2, 6)
        if length_days or end > start
    ]


def test_an_old_app_never_gets_time_outside_a_real_window():
    cases = [
        ScheduleEventDto.model_validate(
            {
                "id": uuid.uuid4(),
                "entityId": uuid.uuid4(),
                "version": "20261210-1",
                "timers": {"timer": None, "idleTimer": None},
                "notificationSettings": None,
                **case["event"],
            }
        )
        for case in vectors.build()["cases"]
        if case["event"]["availabilityType"] == "ScheduledAccess"
    ]
    range_from, range_to = NOW - datetime.timedelta(days=30), NOW + datetime.timedelta(days=60)
    opened = 0
    for event in cases + grid():
        real = expand(full_reading(event), range_from, range_to).occurrences
        shaped = old_reading(old_shape(event, NOW))
        for opens, closes in expand(shaped, range_from, range_to).occurrences:
            if closes < NOW:
                continue
            opened += 1
            assert any(start <= opens and closes <= end for start, end in real), (event, opens, closes)
        # Something the old app can still open, whenever a whole window is still ahead.
        if any(opens > NOW for opens, _ in real):
            assert any(closes > NOW for _, closes in expand(shaped, range_from, range_to).occurrences), event
    assert opened > 1000
