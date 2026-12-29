from datetime import date, time, timedelta
from typing import Annotated, Self

from pydantic import BaseModel, Field, NonNegativeInt, PlainSerializer, model_validator

from apps.schedule.domain.constants import NotificationTriggerType, PeriodicityType, TimerType
from apps.schedule.errors import (
    AtTimeFieldRequiredError,
    FromTimeToTimeRequiredError,
    IntervalPeriodicityError,
    IntervalRangeError,
    IntervalStartDateRequiredError,
    LengthDaysRangeError,
    SelectedDateRequiredError,
    TimerRequiredError,
    WeekdaysPeriodicityError,
    WeekdaysValueError,
)

# ISO weekdays of the WEEKDAYS periodicity
WORKING_DAYS = [1, 2, 3, 4, 5]


def wall_clock(value: time) -> time:
    """The time of day without its offset. Callers mix naive and UTC-aware times (the seed config does), and
    Python refuses to order the two; the column stores the wall-clock time either way."""
    return value.replace(tzinfo=None)


# The longest window, in days after the day it opens (the admin's "Days after start" field offers 0 to 30).
MAX_LENGTH_DAYS = 30

# The largest `interval` its smallint column holds.
MAX_INTERVAL = 32767


def lasts_a_day(start_time: time | None, end_time: time | None, length_days: int | None) -> bool:
    """Whether a window is open for 24 hours or more. The original model's time pair always closes sooner."""
    if not length_days or start_time is None or end_time is None:
        return False
    return length_days > 1 or wall_clock(end_time) >= wall_clock(start_time)


def repeats_beyond_original(
    periodicity: PeriodicityType | str, interval: int, weekdays: list[int] | None, selected_date: date | None
) -> bool:
    """Whether a rule repeats in a way the original model can't hold: every N, or a WEEKLY event on anything but
    selected_date's weekday, the only one that model repeats on."""
    if interval > 1:
        return True
    if periodicity != PeriodicityType.WEEKLY or not weekdays or not selected_date:
        return False
    return set(weekdays) != {selected_date.isoweekday()}


# Pydantic v1 sent seconds to the client.  Use this to maintain API contract with older clients.
TimedeltaSeconds = Annotated[
    timedelta, PlainSerializer(lambda v: v.total_seconds(), return_type=float, when_used="json")
]


class BasePeriodicity(BaseModel):
    """Periodicity of an event"""

    type: PeriodicityType
    start_date: date | None = None
    end_date: date | None = None
    selected_date: Annotated[
        date | None,
        Field(
            None,
            description="If type is WEEKLY, MONTHLY or ONCE, selectedDate must be set.",
        ),
    ]

    weekdays: Annotated[
        list[int] | None,
        Field(
            None,
            description="ISO weekdays (1 = Monday ... 7 = Sunday) a WEEKLY event opens on. WEEKDAYS is always "
            "[1, 2, 3, 4, 5]. Derived from selectedDate when not sent.",
        ),
    ]
    interval: Annotated[
        int,
        Field(1, description="Every N days (DAILY) or weeks (WEEKLY), counted from startDate."),
    ]

    @model_validator(mode="after")
    def validate_periodicity(self) -> Self:
        if (
            self.type
            in [
                PeriodicityType.ONCE,
                PeriodicityType.WEEKLY,
                PeriodicityType.MONTHLY,
            ]
            and not self.selected_date
        ):
            raise SelectedDateRequiredError()

        if self.weekdays is not None:
            if not self.weekdays or any(not 1 <= day <= 7 for day in self.weekdays):
                raise WeekdaysValueError()
            if self.type == PeriodicityType.WEEKDAYS:
                if sorted(set(self.weekdays)) != WORKING_DAYS:
                    raise WeekdaysPeriodicityError()
            elif self.type != PeriodicityType.WEEKLY:
                raise WeekdaysPeriodicityError()

        if not 1 <= self.interval <= MAX_INTERVAL:
            raise IntervalRangeError()
        if self.interval > 1:
            if self.type not in (PeriodicityType.DAILY, PeriodicityType.WEEKLY):
                raise IntervalPeriodicityError()
            if not self.start_date:
                raise IntervalStartDateRequiredError()
        return self

    @property
    def effective_weekdays(self) -> list[int] | None:
        """The weekdays the rule opens on, sorted: as sent, or derived the way the original model reads them.

        Derived values are never written back to the model, so editing selected_date or type later can't leave a
        stale value behind.
        """
        if self.weekdays is not None:
            return sorted(set(self.weekdays))
        if self.type == PeriodicityType.WEEKLY and self.selected_date:
            return [self.selected_date.isoweekday()]
        if self.type == PeriodicityType.WEEKDAYS:
            return list(WORKING_DAYS)
        return None

    @property
    def is_extended(self) -> bool:
        """Whether the rule needs a client that reads weekdays and interval: the original model can't hold it."""
        return repeats_beyond_original(self.type, self.interval, self.effective_weekdays, self.selected_date)


class BaseEvent(BaseModel):
    """Event of a schedule"""

    start_time: Annotated[
        time | None,
        Field(
            None,
            description="If periodicity is not AlwaysAvailable, must be set.",
        ),
    ]
    end_time: Annotated[
        time | None,
        Field(
            None,
            description="If periodicity is not AlwaysAvailable, must be set.",
        ),
    ]
    access_before_schedule: Annotated[
        bool | None,
        Field(
            None,
            description="If periodicity is not AlwaysAvailable, must be set.",
        ),
    ]
    one_time_completion: Annotated[
        bool | None,
        Field(
            None,
            description="If periodicity is AlwaysAvailable, must be set.",
        ),
    ]
    timer: Annotated[
        TimedeltaSeconds | None,
        Field(
            None,
            description="If timer_type is TIMER or IDLE, timer must be set.  In responses the client expects a float.",
            examples=["00:01:00"],
        ),
    ]
    timer_type: TimerType
    length_days: Annotated[
        int | None,
        Field(
            None,
            description="The window closes length_days days after the day it opens, at end_time: 0 the same day, "
            "1 the next day. Derived from start_time and end_time when not sent. Not used for AlwaysAvailable.",
        ),
    ]

    @model_validator(mode="after")
    def validate_timer(self) -> Self:
        if self.timer_type != TimerType.NOT_SET and not self.timer:
            raise TimerRequiredError()
        return self

    @model_validator(mode="after")
    def validate_length_days(self) -> Self:
        if self.length_days is not None and not 0 <= self.length_days <= MAX_LENGTH_DAYS:
            raise LengthDaysRangeError()
        return self


class BaseNotificationSetting(BaseModel):
    """Notification settings of an event"""

    trigger_type: NotificationTriggerType
    from_time: Annotated[
        time | None,
        Field(
            None,
            description="If triggerType is RANDOM, fromTime must be set.",
        ),
    ]
    to_time: Annotated[
        time | None,
        Field(
            None,
            description="If triggerType is RANDOM, toTime must be set.",
        ),
    ]
    at_time: Annotated[
        time | None,
        Field(
            None,
            description="If triggerType is FIXED, atTime must be set.",
        ),
    ]
    order: int | None = None

    @model_validator(mode="after")
    def validate_notification(self) -> Self:
        if self.trigger_type == NotificationTriggerType.FIXED:
            if not self.at_time:
                raise AtTimeFieldRequiredError()
        elif self.trigger_type == NotificationTriggerType.RANDOM:
            if not self.from_time or not self.to_time:
                raise FromTimeToTimeRequiredError()
        return self


class BaseReminderSetting(BaseModel):
    """Reminder settings of an event"""

    activity_incomplete: NonNegativeInt
    reminder_time: time
