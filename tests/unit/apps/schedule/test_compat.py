import datetime
import uuid

import pytest

from apps.schedule.domain.constants import PeriodicityType
from apps.schedule.domain.schedule.compat import needs_old_shape, old_shape, parse_version
from apps.schedule.domain.schedule.internal import ScheduleEvent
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
    [("2.0.1", (2, 0, 1)), ("2.0.1 (412)", (2, 0, 1)), ("10", (10,)), ("", None), (None, None), ("beta", None)],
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


def test_a_window_longer_than_a_day_is_cut_to_the_day_it_opens():
    # Monday 07:30 to Wednesday 08:00: this week's window has closed, so next Monday's, cut to Monday.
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
    assert window(shaped) == (PeriodicityType.ONCE, datetime.date(2026, 12, 14), "07:30", "23:59", 0)
    assert shaped.id == event.id
    assert shaped.availability.startDate is None and shaped.availability.endDate is None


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
