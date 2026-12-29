import datetime
import uuid
from datetime import date

from pydantic import NonNegativeInt, field_validator

from apps.schedule.domain.constants import AvailabilityType, NotificationTriggerType, PeriodicityType
from apps.schedule.domain.schedule import BaseEvent, BaseNotificationSetting, BasePeriodicity, BaseReminderSetting
from apps.schedule.errors import HourRangeError, MinuteRangeError
from apps.shared.domain import PublicModel

__all__ = [
    "PublicPeriodicity",
    "PublicEvent",
    "ActivityEventCount",
    "FlowEventCount",
    "PublicEventCount",
    "PublicEventByUser",
    "HourMinute",
    "TimerDto",
    "EventAvailabilityDto",
    "ScheduleEventDto",
]


class PublicPeriodicity(PublicModel, BasePeriodicity):
    pass


class PublicNotificationSetting(PublicModel, BaseNotificationSetting):
    id: uuid.UUID


class PublicReminderSetting(PublicModel, BaseReminderSetting):
    id: uuid.UUID


class PublicNotification(PublicModel):
    notifications: list[PublicNotificationSetting] | None = None
    reminder: PublicReminderSetting | None = None


class PublicEvent(PublicModel, BaseEvent):
    id: uuid.UUID
    periodicity: PublicPeriodicity
    respondent_id: uuid.UUID | None = None
    activity_id: uuid.UUID | None = None
    flow_id: uuid.UUID | None = None
    notification: PublicNotification | None = None
    version: str | None = None


class ActivityEventCount(PublicModel):
    count: int
    activity_id: uuid.UUID
    activity_name: str


class FlowEventCount(PublicModel):
    count: int
    flow_id: uuid.UUID
    flow_name: str


class PublicEventCount(PublicModel):
    activity_events: list[ActivityEventCount] | None = None
    flow_events: list[FlowEventCount] | None = None


class HourMinute(PublicModel):
    hours: NonNegativeInt
    minutes: NonNegativeInt

    @field_validator("hours")
    @classmethod
    def validate_hour(cls, value):
        if value > 23:
            raise HourRangeError()
        return value

    @field_validator("minutes")
    @classmethod
    def validate_minute(cls, value):
        if value > 59:
            raise MinuteRangeError()
        return value


class TimerDto(PublicModel):
    timer: HourMinute | None = None
    idleTimer: HourMinute | None = None


class ReminderSettingDTO(PublicModel):
    activity_incomplete: int
    reminder_time: HourMinute


class NotificationSettingDTO(PublicModel):
    trigger_type: NotificationTriggerType
    from_time: HourMinute | None = None
    to_time: HourMinute | None = None
    at_time: HourMinute | None = None


class NotificationDTO(PublicModel):
    notifications: list[NotificationSettingDTO] | None = None
    reminder: ReminderSettingDTO | None = None


class EventAvailabilityDto(PublicModel):
    oneTimeCompletion: bool | None = None
    periodicityType: PeriodicityType
    timeFrom: HourMinute | None = None
    timeTo: HourMinute | None = None
    allowAccessBeforeFromTime: bool | None = None
    startDate: date | None = None
    endDate: date | None = None
    # ISO weekdays (1 = Monday ... 7 = Sunday) for WEEKLY and WEEKDAYS
    weekdays: list[int] | None = None
    # Every N days (DAILY) or weeks (WEEKLY), counted from startDate
    interval: int = 1
    # The window closes lengthDays days after the day it opens, at timeTo. Null for AlwaysAvailable.
    lengthDays: int | None = None


class ScheduleEventDto(PublicModel):
    id: uuid.UUID
    entityId: uuid.UUID
    availability: EventAvailabilityDto
    selectedDate: date | None = None
    timers: TimerDto
    availabilityType: AvailabilityType
    notificationSettings: NotificationDTO | None = None
    version: str | None = None


class PublicEventByUser(PublicModel):
    applet_id: uuid.UUID
    events: list[ScheduleEventDto] | None = None


class ExportEventHistoryDto(PublicModel):
    applet_id: uuid.UUID
    applet_version: str
    applet_name: str
    user_id: uuid.UUID | None = None
    subject_id: uuid.UUID | None = None
    event_id: uuid.UUID
    event_type: str
    event_version: str
    event_version_created_at: datetime.datetime
    event_version_updated_at: datetime.datetime
    event_version_is_deleted: bool
    linked_with_applet_at: datetime.datetime
    event_updated_by: uuid.UUID | None = None
    activity_or_flow_id: uuid.UUID
    activity_or_flow_name: str
    activity_or_flow_hidden: bool
    access_before_schedule: bool | None = None
    one_time_completion: bool | None = None
    periodicity: str
    start_date: date | None = None
    start_time: datetime.time
    end_date: date | None = None
    end_time: datetime.time
    selected_date: date | None = None
    weekdays: list[int] | None = None
    interval: int = 1
    length_days: int | None = None


class ExportDeviceHistoryDto(PublicModel):
    user_id: uuid.UUID
    device_id: str
    event_id: uuid.UUID
    event_version: str
    start_date: date | None = None
    start_time: datetime.time
    end_date: date | None = None
    end_time: datetime.time
    weekdays: list[int] | None = None
    interval: int = 1
    length_days: int | None = None
    access_before_schedule: bool | None = None
    created_at: datetime.datetime
    user_time_zone: str | None = None
