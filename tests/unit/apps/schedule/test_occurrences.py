import datetime
import os
import pathlib
import subprocess
import sys

import pytest

from apps.schedule.domain.constants import AvailabilityType, PeriodicityType
from apps.schedule.domain.schedule import vectors
from apps.schedule.domain.schedule.occurrences import Rule, expand, is_open

REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
VECTORS_FILE = REPO_ROOT / "docs" / "schedule-vectors.json"

D = datetime.datetime
T = datetime.time
SCHEDULED = AvailabilityType.SCHEDULED_ACCESS


def opens(rule: Rule, range_from: D, range_to: D) -> list[D]:
    return [start for start, _ in expand(rule, range_from, range_to).occurrences]


def test_every_3_days_is_counted_from_the_start_date_across_new_year():
    rule = Rule(SCHEDULED, PeriodicityType.DAILY, T(9), T(10), start_date=datetime.date(2026, 12, 26), interval=3)
    days = [d.date().isoformat() for d in opens(rule, D(2026, 12, 26), D(2027, 1, 8))]
    assert days == ["2026-12-26", "2026-12-29", "2027-01-01", "2027-01-04", "2027-01-07"]


def test_every_2_weeks_counts_monday_weeks_from_the_start_date():
    # Start Wednesday Dec 2: its week (Mon Nov 30) is on, but Monday Nov 30 is before the start date.
    rule = Rule(
        SCHEDULED,
        PeriodicityType.WEEKLY,
        T(9),
        T(10),
        start_date=datetime.date(2026, 12, 2),
        weekdays=(6, 1),
        interval=2,
    )
    days = [d.date().isoformat() for d in opens(rule, D(2026, 11, 30), D(2027, 1, 4))]
    assert days == ["2026-12-05", "2026-12-14", "2026-12-19", "2026-12-28", "2027-01-02"]


def test_every_2_weeks_counts_sunday_as_the_last_day_of_its_week():
    # Start Wednesday Dec 2: Sunday Dec 6 ends the same Monday week, so it is on.
    rule = Rule(
        SCHEDULED, PeriodicityType.WEEKLY, T(9), T(10), start_date=datetime.date(2026, 12, 2), weekdays=(7,), interval=2
    )
    days = [d.date().isoformat() for d in opens(rule, D(2026, 11, 30), D(2027, 1, 11))]
    assert days == ["2026-12-06", "2026-12-20", "2027-01-03"]


def test_monthly_31st_clamps_to_short_months_and_comes_back():
    rule = Rule(SCHEDULED, PeriodicityType.MONTHLY, T(9), T(10), selected_date=datetime.date(2026, 1, 31))
    days = [d.date().isoformat() for d in opens(rule, D(2026, 1, 1), D(2026, 6, 1))]
    assert days == ["2026-01-31", "2026-02-28", "2026-03-31", "2026-04-30", "2026-05-31"]


def test_last_overnight_window_is_cut_at_the_end_of_the_end_date():
    rule = Rule(
        SCHEDULED,
        PeriodicityType.DAILY,
        T(22),
        T(6),
        start_date=datetime.date(2026, 3, 6),
        end_date=datetime.date(2026, 3, 8),
        length_days=1,
    )
    assert expand(rule, D(2026, 3, 1), D(2026, 3, 15)).occurrences[-1] == (D(2026, 3, 8, 22), D(2026, 3, 9))


def test_overlapping_windows_merge_and_touching_ones_do_not():
    overlapping = Rule(
        SCHEDULED,
        PeriodicityType.DAILY,
        T(9),
        T(9),
        start_date=datetime.date(2026, 3, 1),
        end_date=datetime.date(2026, 3, 4),
        length_days=2,
    )
    assert expand(overlapping, D(2026, 3, 1), D(2026, 3, 15)).windows == [(D(2026, 3, 1, 9), D(2026, 3, 5))]
    touching = Rule(
        SCHEDULED,
        PeriodicityType.DAILY,
        T(0),
        T(0),
        start_date=datetime.date(2026, 3, 1),
        end_date=datetime.date(2026, 3, 2),
        length_days=1,
    )
    assert expand(touching, D(2026, 3, 1), D(2026, 3, 15)).windows == [
        (D(2026, 3, 1), D(2026, 3, 2)),
        (D(2026, 3, 2), D(2026, 3, 3)),
    ]


def test_access_before_start_opens_the_day_but_keeps_the_identity():
    rule = Rule(SCHEDULED, PeriodicityType.DAILY, T(9), T(17), start_date=datetime.date(2026, 3, 1), access_before=True)
    expansion = expand(rule, D(2026, 3, 1), D(2026, 3, 2))
    assert expansion.occurrences == [(D(2026, 3, 1, 9), D(2026, 3, 1, 17))]
    assert is_open(expansion, D(2026, 3, 1, 7))
    assert not is_open(expansion, D(2026, 3, 1, 17))


def test_always_available_with_dates_opens_at_the_start_time_and_closes_at_the_end_of_the_end_date():
    rule = Rule(
        AvailabilityType.ALWAYS_AVAILABLE,
        PeriodicityType.ALWAYS,
        T(9),
        T(17),
        start_date=datetime.date(2026, 12, 1),
        end_date=datetime.date(2026, 12, 5),
    )
    assert expand(rule, D(2026, 11, 1), D(2027, 1, 1)).windows == [(D(2026, 12, 1, 9), D(2026, 12, 6))]


def test_always_available_with_access_before_the_start_opens_at_midnight_of_the_start_date():
    rule = Rule(
        AvailabilityType.ALWAYS_AVAILABLE,
        PeriodicityType.ALWAYS,
        T(9),
        T(17),
        start_date=datetime.date(2026, 12, 1),
        access_before=True,
    )
    assert expand(rule, D(2026, 11, 1), D(2027, 1, 1)).windows == [(D(2026, 12, 1), None)]


def test_an_end_date_on_the_calendar_s_last_day_is_no_end():
    rule = Rule(
        SCHEDULED, PeriodicityType.DAILY, T(22), T(6), start_date=datetime.date(2026, 3, 1), end_date=datetime.date.max
    )
    assert opens(rule, D(2026, 3, 1), D(2026, 3, 3)) == [D(2026, 3, 1, 22), D(2026, 3, 2, 22)]
    always = Rule(
        AvailabilityType.ALWAYS_AVAILABLE, PeriodicityType.ALWAYS, T(0), T(23, 59), end_date=datetime.date.max
    )
    assert is_open(expand(always, D(2026, 3, 1), D(2026, 3, 3)), D(2026, 3, 2))


@pytest.mark.parametrize(
    "periodicity", (PeriodicityType.DAILY, PeriodicityType.WEEKLY, PeriodicityType.WEEKDAYS, PeriodicityType.MONTHLY)
)
def test_ranges_at_the_calendar_s_ends_are_read_without_failing(periodicity):
    for start, day in ((datetime.date.min, D(1, 1, 1)), (datetime.date(9999, 1, 1), D(9999, 12, 31))):
        rule = Rule(SCHEDULED, periodicity, T(9), T(10), start_date=start, selected_date=start, length_days=30)
        assert expand(rule, day, day + datetime.timedelta(hours=23)).occurrences


def test_legacy_equal_times_never_open():
    rule = Rule(SCHEDULED, PeriodicityType.DAILY, T(9), T(9), start_date=datetime.date(2026, 3, 1), length_days=0)
    assert expand(rule, D(2026, 3, 1), D(2026, 3, 5)).windows == []


def test_missing_new_fields_read_the_old_way():
    # An event from before the new fields: an earlier end time is the next day, WEEKLY uses selected_date's weekday.
    rule = Rule.from_dto(
        {"periodicityType": "WEEKLY", "timeFrom": {"hours": 22, "minutes": 0}, "timeTo": {"hours": 2, "minutes": 0}},
        "2026-12-06",
        "ScheduledAccess",
    )
    assert rule.effective_length_days == 1
    assert rule.effective_weekdays == (7,)


def test_checked_in_vectors_match_the_generator():
    assert VECTORS_FILE.read_text() == vectors.render(), (
        "docs/schedule-vectors.json is out of date: regenerate it with "
        "`PYTHONPATH=src uv run python -m apps.schedule.domain.schedule.vectors > docs/schedule-vectors.json`"
    )


@pytest.mark.parametrize("time_zone", ["UTC", "America/New_York", "Asia/Kolkata"])
def test_vectors_do_not_depend_on_the_time_zone(time_zone: str):
    env = {**os.environ, "TZ": time_zone, "PYTHONPATH": str(REPO_ROOT / "src")}
    result = subprocess.run(
        [sys.executable, "-m", "apps.schedule.domain.schedule.vectors"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout == vectors.render()
