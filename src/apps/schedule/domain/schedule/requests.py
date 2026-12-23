import uuid
from datetime import time
from typing import Annotated, Self, cast

from pydantic import Field, field_validator, model_validator

from apps.schedule.domain.constants import NotificationTriggerType, PeriodicityType
from apps.schedule.domain.schedule.base import (
    BaseEvent,
    BaseNotificationSetting,
    BasePeriodicity,
    BaseReminderSetting,
    lasts_a_day,
    wall_clock,
)
from apps.schedule.errors import (
    ActivityOrFlowRequiredError,
    ExtendedScheduleNotEnabledError,
    LengthDaysPeriodicityError,
    OneTimeCompletionCaseError,
    SameDayWindowTimesError,
    StartEndTimeAccessBeforeScheduleCaseError,
    StartEndTimeEqualError,
    UnavailableActivityOrFlowError,
)
from apps.shared.domain import InternalModel, PublicModel
from config import settings

__all__ = [
    "EventRequest",
    "PeriodicityRequest",
    "NotificationSettingRequest",
    "ReminderSettingRequest",
    "EventUpdateRequest",
    "Notification",
]


def _clock(value: time | None) -> time:
    return wall_clock(cast(time, value))


class PeriodicityRequest(BasePeriodicity, PublicModel):
    pass


class NotificationSettingRequest(BaseNotificationSetting, PublicModel):
    pass


class ReminderSettingRequest(BaseReminderSetting, PublicModel):
    pass


class Notification(PublicModel):
    notifications: list[NotificationSettingRequest] | None = None
    reminder: ReminderSettingRequest | None = None

    @field_validator("notifications")
    @classmethod
    def validate_notification_order(cls, value):
        if value:
            # set order of notifications
            for i, notification in enumerate(value, start=1):
                notification.order = i
        return value


class EventUpdateRequest(BaseEvent, InternalModel):
    periodicity: PeriodicityRequest
    notification: Notification | None = None

    @model_validator(mode="after")
    def validate_optional_fields(self) -> Self:  # noqa: C901
        # if periodicity is Always, one_time_completion must be set.
        if self.periodicity.type == PeriodicityType.ALWAYS and not isinstance(self.one_time_completion, bool):
            raise OneTimeCompletionCaseError()

        start_time = self.start_time
        end_time = self.end_time
        # if periodicity is not Always, start_time and end_time, access_before_schedule must be set
        if self.periodicity.type != PeriodicityType.ALWAYS:
            if not start_time or not end_time or not isinstance(self.access_before_schedule, bool):
                raise StartEndTimeAccessBeforeScheduleCaseError()

            # Every comparison below is by the wall clock: a request may mix naive and UTC-aware times.
            start_time, end_time = wall_clock(start_time), wall_clock(end_time)

            if self.length_days is None:
                if start_time == end_time:
                    raise StartEndTimeEqualError()
            elif self.length_days == 0 and end_time <= start_time:
                raise SameDayWindowTimesError()

            # A window of 24 hours or more covers every time of day, so any notification time falls inside it.
            covers_whole_day = lasts_a_day(start_time, end_time, self.effective_length_days)

            if (covers_whole_day or self.periodicity.is_extended) and not settings.schedule.extended_shapes:
                raise ExtendedScheduleNotEnabledError()

            # validate notification time
            if self.notification and not covers_whole_day:
                if self.notification.notifications:
                    for notification in self.notification.notifications:
                        # keep same logic if the event is not cross-day
                        if start_time < end_time:
                            if notification.trigger_type == NotificationTriggerType.FIXED and (
                                _clock(notification.at_time) < start_time or _clock(notification.at_time) > end_time
                            ):
                                raise UnavailableActivityOrFlowError()

                            if notification.trigger_type == NotificationTriggerType.RANDOM and (
                                _clock(notification.from_time) < start_time
                                or _clock(notification.from_time) > end_time
                                or _clock(notification.to_time) < start_time
                                or _clock(notification.to_time) > end_time
                            ):
                                raise UnavailableActivityOrFlowError()
                        # logic for cross-day events
                        else:
                            if notification.trigger_type == NotificationTriggerType.FIXED and (
                                _clock(notification.at_time) < start_time and _clock(notification.at_time) > end_time
                            ):
                                raise UnavailableActivityOrFlowError()

                            if notification.trigger_type == NotificationTriggerType.RANDOM and (
                                (
                                    _clock(notification.from_time) < start_time
                                    and _clock(notification.from_time) > end_time
                                )
                                or (
                                    _clock(notification.to_time) < start_time
                                    and _clock(notification.to_time) > end_time
                                )
                            ):
                                raise UnavailableActivityOrFlowError()

                if self.notification.reminder:
                    reminder = self.notification.reminder
                    # keep same logic if the event is not cross-day
                    if start_time < end_time:
                        if _clock(reminder.reminder_time) < start_time or _clock(reminder.reminder_time) > end_time:
                            raise UnavailableActivityOrFlowError()
                    else:
                        if _clock(reminder.reminder_time) < start_time and _clock(reminder.reminder_time) > end_time:
                            raise UnavailableActivityOrFlowError()
        elif start_time == end_time:
            # Unchanged for AlwaysAvailable: equal times (both unset included) are refused, as before.
            raise StartEndTimeEqualError()
        elif self.length_days is not None:
            raise LengthDaysPeriodicityError()

        return self

    @property
    def effective_length_days(self) -> int | None:
        """length_days as sent, or derived the way older clients mean it: an earlier end time is the next day.

        Not written back to the model, so editing start_time or end_time later can't leave a stale value behind.
        """
        if self.length_days is not None or self.periodicity.type == PeriodicityType.ALWAYS:
            return self.length_days
        if not self.start_time or not self.end_time:
            return None
        return 1 if wall_clock(self.end_time) < wall_clock(self.start_time) else 0


class EventRequest(EventUpdateRequest):
    respondent_id: uuid.UUID | None = None
    activity_id: Annotated[
        uuid.UUID | None,
        Field(
            None,
            description="If flow_id is not set, activity_id must be set.",
        ),
    ]
    flow_id: Annotated[
        uuid.UUID | None,
        Field(
            None,
            description="If activity_id is not set, flow_id must be set.",
        ),
    ]

    @model_validator(mode="after")
    def validate_optional_fields_activity_or_flow(self) -> Self:
        if not (bool(self.activity_id) ^ bool(self.flow_id)):
            raise ActivityOrFlowRequiredError()
        return self
