"""The daily EMA schedule export lists an event on the days one of its windows is open.

Each event goes through the export's own query and filter_events, so a field the query doesn't select shows up here.
"""

import datetime
import uuid

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.ext.asyncio import AsyncSession

from apps.activity_flows.domain.flow_create import FlowCreate, FlowItemCreate
from apps.applets.commands.applet_ema import filter_events, get_user_activity_events, get_user_flow_events
from apps.applets.domain.applet_create_update import AppletCreate
from apps.applets.domain.applet_full import AppletFull
from apps.applets.service.applet import AppletService
from apps.schedule.domain.constants import PeriodicityType, TimerType
from apps.schedule.domain.schedule import EventRequest, PeriodicityRequest
from apps.schedule.service.schedule import ScheduleService
from apps.users.domain import User
from apps.workspaces.domain.constants import Role
from apps.workspaces.service.user_applet_access import UserAppletAccessService
from config import settings

D = datetime.date
T = datetime.time
DECEMBER = [D(2026, 12, day) for day in range(1, 32)]


@pytest.fixture
async def applet_with_flow_lucy(
    session: AsyncSession, applet_minimal_data: AppletCreate, tom: User, lucy: User
) -> AppletFull:
    data = applet_minimal_data.model_copy(deep=True)
    data.display_name = "ema schedule"
    data.activity_flows = [
        FlowCreate(
            name="flow",
            description={"en": "flow"},
            items=[FlowItemCreate(activity_key=data.activities[0].key)],
        )
    ]
    applet = await AppletService(session, tom.id).create(data)
    await UserAppletAccessService(session, tom.id, applet.id).add_role(lucy.id, Role.RESPONDENT)
    return applet


@pytest.mark.parametrize("kind", ("activity", "flow"))
@pytest.mark.parametrize(
    "periodicity, start_time, end_time, length_days, expected",
    (
        pytest.param(
            dict(type="DAILY", start_date=D(2026, 12, 1), end_date=D(2026, 12, 9), interval=3),
            T(9),
            T(17),
            0,
            [1, 4, 7],
            id="every 3 days",
        ),
        pytest.param(
            dict(
                type="WEEKLY",
                start_date=D(2026, 12, 1),
                end_date=D(2026, 12, 13),
                selected_date=D(2026, 12, 3),
                weekdays=[1, 4],
            ),
            T(9),
            T(17),
            0,
            [3, 7, 10],
            id="weekly Mon and Thu from a Tuesday",
        ),
        pytest.param(
            # What the new form saves for "every Thursday, from Tuesday Dec 1".
            dict(
                type="WEEKLY",
                start_date=D(2026, 12, 1),
                end_date=D(2026, 12, 13),
                selected_date=D(2026, 12, 3),
                weekdays=[4],
            ),
            T(9),
            T(17),
            0,
            [3, 10],
            id="weekly Thu from a Tuesday",
        ),
        pytest.param(dict(type="ONCE", selected_date=D(2026, 12, 2)), T(9), T(17), 4, [2, 3, 4, 5, 6], id="5 days"),
        pytest.param(
            dict(type="MONTHLY", start_date=D(2026, 12, 1), end_date=D(2026, 12, 31), selected_date=D(2026, 12, 15)),
            T(9),
            T(8),
            2,
            [15, 16, 17],
            id="monthly on the 15th for 2 days",
        ),
        pytest.param(
            dict(type="DAILY", start_date=D(2026, 12, 1), end_date=D(2026, 12, 3)),
            T(0),
            T(0),
            1,
            [1, 2, 3],
            id="all day",
        ),
        pytest.param(
            # The original model, through the original checks: an overnight window also counts the day it closes.
            dict(type="DAILY", start_date=D(2026, 12, 1), end_date=D(2026, 12, 3)),
            T(22),
            T(6),
            None,
            [1, 2, 3, 4],
            id="overnight, original model",
        ),
    ),
)
async def test_event_is_exported_on_the_days_its_window_is_open(
    session: AsyncSession,
    applet_with_flow_lucy: AppletFull,
    tom: User,
    lucy: User,
    mocker: MockerFixture,
    kind: str,
    periodicity: dict,
    start_time: datetime.time,
    end_time: datetime.time,
    length_days: int | None,
    expected: list[int],
):
    mocker.patch.object(settings.schedule, "extended_shapes", True)
    applet = applet_with_flow_lucy
    periodicity = periodicity | dict(type=PeriodicityType(periodicity["type"]))
    event = await ScheduleService(session, tom.id).create_schedule(
        EventRequest(
            respondent_id=lucy.id,
            activity_id=applet.activities[0].id if kind == "activity" else None,
            flow_id=applet.activity_flows[0].id if kind == "flow" else None,
            periodicity=PeriodicityRequest(**periodicity),
            start_time=start_time,
            end_time=end_time,
            length_days=length_days,
            access_before_schedule=False,
            one_time_completion=None,
            timer=None,
            timer_type=TimerType.NOT_SET,
        ),
        applet.id,
    )

    async def exported_ids(day: datetime.date) -> list[uuid.UUID]:
        if kind == "activity":
            return [row.event_id for row in filter_events(await get_user_activity_events(session, day, applet.id), day)]
        return [row.event_id for row in filter_events(await get_user_flow_events(session, day, applet.id), day)]

    exported = []
    for day in DECEMBER:
        if event.id in await exported_ids(day):
            exported.append(day.day)
    assert exported == expected
