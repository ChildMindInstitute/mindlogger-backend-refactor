import uuid
from datetime import date
from typing import Annotated, Self

from pydantic import Field, NonNegativeInt, model_validator

from apps.schedule.domain.constants import AvailabilityType, EventType, PeriodicityType, TimerType
from apps.schedule.domain.schedule.base import (
    WORKING_DAYS,
    BaseEvent,
    BaseNotificationSetting,
    BaseReminderSetting,
    wall_clock,
)
from apps.schedule.domain.schedule.public import (
    EventAvailabilityDto,
    HourMinute,
    NotificationDTO,
    NotificationSettingDTO,
    ReminderSettingDTO,
    ScheduleEventDto,
    TimerDto,
)
from apps.schedule.errors import SelectedDateRequiredError
from apps.shared.domain import InternalModel

__all__ = [
    "Event",
    "ScheduleEvent",
    "EventCreate",
    "EventUpdate",
    "EventFull",
    "NotificationSettingCreate",
    "NotificationSetting",
    "ReminderSettingCreate",
    "ReminderSetting",
]


class EventCreate(BaseEvent, InternalModel):
    applet_id: uuid.UUID
    periodicity: PeriodicityType
    start_date: date | None = None
    end_date: date | None = None
    selected_date: Annotated[
        date | None,
        Field(
            None,
            description="If type is WEEKLY, MONTHLY or ONCE, selectedDate must be set.",
        ),
    ]
    weekdays: list[int] | None = None
    interval: int = 1
    user_id: uuid.UUID | None = None
    activity_id: uuid.UUID | None = None
    activity_flow_id: uuid.UUID | None = None
    event_type: EventType

    @model_validator(mode="after")
    def validate_periodicity(self) -> Self:
        if (
            self.periodicity
            in [
                PeriodicityType.ONCE,
                PeriodicityType.WEEKLY,
                PeriodicityType.MONTHLY,
            ]
            and not self.selected_date
        ):
            raise SelectedDateRequiredError()
        return self

    @model_validator(mode="after")
    def fill_derived_fields(self) -> Self:
        """Rows are stored with length_days and weekdays filled in, whichever path built them (seed, test data).

        Only None is filled, so the assignment can't loop under validate_assignment.
        """
        if (
            self.length_days is None
            and self.periodicity != PeriodicityType.ALWAYS
            and self.start_time
            and self.end_time
        ):
            self.length_days = 1 if wall_clock(self.end_time) < wall_clock(self.start_time) else 0
        if self.weekdays is None:
            if self.periodicity == PeriodicityType.WEEKLY and self.selected_date:
                self.weekdays = [self.selected_date.isoweekday()]
            elif self.periodicity == PeriodicityType.WEEKDAYS:
                self.weekdays = list(WORKING_DAYS)
        return self


class EventUpdate(EventCreate):
    pass


class Event(EventCreate, InternalModel):
    id: uuid.UUID
    version: str


class NotificationSettingCreate(BaseNotificationSetting, InternalModel):
    event_id: uuid.UUID


class NotificationSetting(NotificationSettingCreate, InternalModel):
    id: uuid.UUID


class ReminderSettingCreate(BaseReminderSetting, InternalModel):
    event_id: uuid.UUID


class ReminderSetting(ReminderSettingCreate, InternalModel):
    id: uuid.UUID


class EventFull(InternalModel, BaseEvent):
    id: uuid.UUID
    periodicity: PeriodicityType
    start_date: date | None = None
    end_date: date | None = None
    selected_date: Annotated[
        date | None,
        Field(
            None,
            description="If type is WEEKLY, MONTHLY or ONCE, selectedDate must be set.",
        ),
    ]
    weekdays: list[int] | None = None
    interval: int = 1
    user_id: uuid.UUID | None = None
    activity_id: uuid.UUID | None = None
    flow_id: uuid.UUID | None = None
    version: str
    event_type: EventType


class ScheduleEvent(EventFull):
    notifications: list[NotificationSetting] | None = None
    reminder: ReminderSetting | None = None

    def to_schedule_event_dto(self) -> ScheduleEventDto:
        """Convert event to dto."""
        timers = TimerDto(
            timer=HourMinute(
                hours=NonNegativeInt(self.timer.seconds // 3600 if self.timer else 0),
                minutes=NonNegativeInt(self.timer.seconds // 60 % 60 if self.timer else 0),
            )
            if self.timer_type == TimerType.TIMER
            else None,
            idleTimer=HourMinute(
                hours=NonNegativeInt(self.timer.seconds // 3600 if self.timer else 0),
                minutes=NonNegativeInt(self.timer.seconds // 60 % 60 if self.timer else 0),
            )
            if self.timer_type == TimerType.IDLE
            else None,
        )

        availability_type = (
            AvailabilityType.ALWAYS_AVAILABLE
            if self.periodicity == PeriodicityType.ALWAYS
            else AvailabilityType.SCHEDULED_ACCESS
        )

        availability = EventAvailabilityDto(
            oneTimeCompletion=self.one_time_completion,
            periodicityType=self.periodicity,
            timeFrom=HourMinute(
                hours=NonNegativeInt(self.start_time.hour if self.start_time else 0),
                minutes=NonNegativeInt(self.start_time.minute if self.start_time else 0),
            ),
            timeTo=HourMinute(
                hours=NonNegativeInt(self.end_time.hour if self.end_time else 0),
                minutes=NonNegativeInt(self.end_time.minute if self.end_time else 0),
            ),
            allowAccessBeforeFromTime=self.access_before_schedule,
            startDate=self.start_date,
            endDate=self.end_date,
            weekdays=self.weekdays,
            interval=self.interval,
            lengthDays=self.length_days,
        )

        notification_settings = None
        if self.notifications or self.reminder:
            notifications_dto = None
            reminder_dto = None
            if self.notifications:
                notifications_dto = [
                    NotificationSettingDTO(
                        trigger_type=notification.trigger_type,
                        from_time=HourMinute(
                            hours=NonNegativeInt(notification.from_time.hour),
                            minutes=NonNegativeInt(notification.from_time.minute),
                        )
                        if notification.from_time
                        else None,
                        to_time=HourMinute(
                            hours=NonNegativeInt(notification.to_time.hour),
                            minutes=NonNegativeInt(notification.to_time.minute),
                        )
                        if notification.to_time
                        else None,
                        at_time=HourMinute(
                            hours=NonNegativeInt(notification.at_time.hour),
                            minutes=NonNegativeInt(notification.at_time.minute),
                        )
                        if notification.at_time
                        else None,
                    )
                    for notification in self.notifications
                ]
            if self.reminder:
                reminder_dto = ReminderSettingDTO(
                    activity_incomplete=self.reminder.activity_incomplete,
                    reminder_time=HourMinute(
                        hours=NonNegativeInt(self.reminder.reminder_time.hour),
                        minutes=NonNegativeInt(self.reminder.reminder_time.minute),
                    ),
                )
            notification_settings = NotificationDTO(notifications=notifications_dto, reminder=reminder_dto)

        return ScheduleEventDto(
            id=self.id,
            entityId=self.activity_id if self.activity_id else self.flow_id,
            timers=timers,
            availabilityType=availability_type,
            availability=availability,
            selectedDate=self.selected_date,
            notificationSettings=notification_settings,
            version=self.version,
        )
