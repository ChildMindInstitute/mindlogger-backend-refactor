"""The migration's backfill describes every old row with the same windows the old fields did.

Old-style rows (new columns empty) are written for every periodicity, the migration's own BACKFILL_SQL runs on them,
and each row's windows are expanded twice: read the old way (no new fields: an earlier end time is the next day,
WEEKLY uses selected_date's weekday) and from the backfilled columns. They must be identical, and the backfilled
values must equal what the backend derives for rows it writes itself (EventCreate).
"""

import datetime
import importlib.util
import pathlib
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from apps.applets.domain.applet_full import AppletFull
from apps.schedule.domain.constants import AvailabilityType, EventType, PeriodicityType
from apps.schedule.domain.schedule.internal import EventCreate
from apps.schedule.domain.schedule.occurrences import Rule, expand

MIGRATION = next(
    pathlib.Path(__file__)
    .resolve()
    .parents[4]
    .joinpath("src/infrastructure/database/migrations/versions")
    .glob("*-add_weekdays_interval_length_days_to_events.py")
)
_spec = importlib.util.spec_from_file_location("backfill_migration", MIGRATION)
assert _spec and _spec.loader
_migration = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_migration)

D = datetime.date
T = datetime.time

# periodicity, start, end, start_date, end_date, selected_date, expected weekdays, expected length_days
OLD_ROWS = [
    ("ONCE", T(9), T(17), None, None, D(2026, 12, 21), None, 0),
    ("ONCE", T(22), T(6), None, None, D(2026, 12, 21), None, 1),
    ("DAILY", T(9), T(17), D(2026, 12, 1), D(2026, 12, 20), None, None, 0),
    ("DAILY", T(22), T(6), D(2026, 12, 1), D(2026, 12, 20), None, None, 1),
    ("DAILY", T(0), T(23, 59), D(2026, 12, 1), D(2026, 12, 20), None, None, 0),
    ("DAILY", T(9), T(9), D(2026, 12, 1), D(2026, 12, 20), None, None, 0),
    ("WEEKLY", T(8), T(10), D(2026, 12, 1), D(2026, 12, 31), D(2026, 12, 6), [7], 0),
    ("WEEKLY", T(22), T(2), D(2026, 12, 1), D(2026, 12, 31), D(2026, 12, 7), [1], 1),
    ("WEEKDAYS", T(8), T(10), D(2026, 12, 1), D(2026, 12, 31), None, [1, 2, 3, 4, 5], 0),
    ("MONTHLY", T(8), T(10), D(2026, 1, 1), D(2026, 12, 31), D(2026, 1, 31), None, 0),
    ("ALWAYS", None, None, None, None, None, None, None),
]


def rule(row: dict, *, old_reading: bool) -> Rule:
    always = row["periodicity"] == PeriodicityType.ALWAYS
    return Rule(
        availability_type=AvailabilityType.ALWAYS_AVAILABLE if always else AvailabilityType.SCHEDULED_ACCESS,
        periodicity=PeriodicityType(row["periodicity"]),
        time_from=row["start_time"] or T(0),
        time_to=row["end_time"] or T(0),
        start_date=row["start_date"],
        end_date=row["end_date"],
        selected_date=row["selected_date"],
        weekdays=None if old_reading or row["weekdays"] is None else tuple(row["weekdays"]),
        interval=1 if old_reading else row["interval"],
        length_days=None if old_reading else row["length_days"],
    )


@pytest.mark.parametrize("table", ["events"])
async def test_backfill_keeps_every_old_row_s_windows(session: AsyncSession, applet_one: AppletFull, table: str):
    ids = []
    for periodicity, start, end, start_date, end_date, selected, _, _ in OLD_ROWS:
        event_id = uuid.uuid4()
        ids.append(event_id)
        await session.execute(
            text(
                f"INSERT INTO {table} (id, periodicity, start_time, end_time, start_date, end_date, selected_date, "
                "timer_type, event_type, applet_id, activity_id, weekdays, length_days) "
                "VALUES (:id, :periodicity, :start, :end, :start_date, :end_date, :selected, 'NOT_SET', 'activity', "
                ":applet_id, :activity_id, NULL, NULL)"
            ),
            {
                "id": event_id,
                "periodicity": periodicity,
                "start": start,
                "end": end,
                "start_date": start_date,
                "end_date": end_date,
                "selected": selected,
                "applet_id": applet_one.id,
                "activity_id": applet_one.activities[0].id,
            },
        )

    await session.execute(text(_migration.BACKFILL_SQL.format(table=table) + " WHERE id = ANY(:ids)"), {"ids": ids})
    result = await session.execute(
        text(
            f"SELECT id, periodicity, start_time, end_time, start_date, end_date, selected_date, weekdays, interval, "
            f"length_days FROM {table} WHERE id = ANY(:ids)"
        ),
        {"ids": ids},
    )
    rows = {row["id"]: dict(row) for row in result.mappings()}

    range_from, range_to = datetime.datetime(2025, 12, 1), datetime.datetime(2027, 2, 1)
    for event_id, (periodicity, start, end, _, _, selected, weekdays, length_days) in zip(ids, OLD_ROWS):
        row = rows[event_id]
        assert (row["weekdays"], row["interval"], row["length_days"]) == (weekdays, 1, length_days), periodicity

        # The backend derives the same values for rows it writes itself.
        written = EventCreate(
            applet_id=applet_one.id,
            periodicity=PeriodicityType(periodicity),
            start_time=start,
            end_time=end,
            selected_date=selected,
            timer_type="NOT_SET",
            event_type=EventType.ACTIVITY,
            activity_id=applet_one.activities[0].id,
        )
        assert (written.weekdays, written.length_days) == (weekdays, length_days), periodicity

        old = expand(rule(row, old_reading=True), range_from, range_to)
        new = expand(rule(row, old_reading=False), range_from, range_to)
        assert new == old, periodicity
        # Not vacuous: every row that opens at all opens inside the range (equal times never open; ALWAYS has a
        # window, not occurrences).
        if periodicity != "ALWAYS" and start != end:
            assert old.occurrences, periodicity
        if periodicity == "ALWAYS":
            assert old.windows == [(None, None)]
