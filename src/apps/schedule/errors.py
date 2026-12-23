from gettext import gettext as _

from apps.shared.exception import AccessDeniedError, FieldError, InternalServerError, NotFoundError, ValidationError


class EventNotFoundError(NotFoundError):
    message_is_template: bool = True
    message = _("No such event with {key}={value}.")


class PeriodicityNotFoundError(NotFoundError):
    message_is_template: bool = True
    message = _("No such periodicity with {key}={value}.")


class AppletScheduleNotFoundError(NotFoundError):
    message_is_template: bool = True
    message = _("No schedules found for applet {applet_id}")


class AccessDeniedToApplet(AccessDeniedError):
    message = _("Access denied to applet.")


class ActivityOrFlowNotFoundError(NotFoundError):
    message = _("Activity/Flow not found.")


class ScheduleNotFoundError(NotFoundError):
    message = _("Schedule not found.")


class EventAlwaysAvailableExistsError(ValidationError):
    message = _("'AlwaysAvailable' event already exists.")


class EventError(InternalServerError):
    message = _("Event service error.")


class UserEventAlreadyExists(ValidationError):
    message_is_template: bool = True
    message = _("The event {event_id} for user {user_id} already exists.")


class ActivityEventAlreadyExists(ValidationError):
    message_is_template: bool = True
    message = _("The event {event_id} for activity {activity_id} already exists.")


class FlowEventAlreadyExists(ValidationError):
    message_is_template: bool = True
    message = _("The event {event_id} for flow {flow_id} already exists.")


class SelectedDateRequiredError(FieldError):
    message = _("selectedDate is required for this periodicity type.")


class HourRangeError(FieldError):
    message = _("Hours must be between 0 and 23.")


class MinuteRangeError(FieldError):
    message = _("Minutes must be between 0 and 59.")


class ActivityOrFlowRequiredError(FieldError):
    message = _("Either activity_id or flow_id must be provided.")


class OneTimeCompletionCaseError(FieldError):
    message = _("one_time_completion must be set if periodicity is ALWAYS.")


class StartEndTimeAccessBeforeScheduleCaseError(FieldError):
    message = _("start_time, end_time, access_before_schedule must be set if periodicity is not ALWAYS.")


class StartEndTimeEqualError(FieldError):
    message = _("The start_time and end_time fields can't be equal.")


class UnavailableActivityOrFlowError(FieldError):
    message = _("Activity/flow is unavailable at this time.")


class AtTimeFieldRequiredError(FieldError):
    zero_path = None
    message = _("at_time is required for this trigger type.")


class TimerRequiredError(FieldError):
    zero_path = None
    message = _("Timer is required for this timer type.")


class FromTimeToTimeRequiredError(FieldError):
    zero_path = None
    message = _("from_time and to_time are required for this trigger type.")


class WeekdaysValueError(FieldError):
    message = _("weekdays must be ISO weekdays, 1 (Monday) to 7 (Sunday).")


class WeekdaysPeriodicityError(FieldError):
    message = _("weekdays can only be set for WEEKLY and WEEKDAYS periodicity, and WEEKDAYS is Monday to Friday.")


class IntervalPeriodicityError(FieldError):
    message = _("interval must be 1 for ONCE, MONTHLY and ALWAYS periodicity.")


class IntervalRangeError(FieldError):
    message = _("interval must be between 1 and 32767.")


class IntervalStartDateRequiredError(FieldError):
    message = _("startDate is required when interval is greater than 1.")


class LengthDaysRangeError(FieldError):
    message = _("length_days must be between 0 and 30.")


class LengthDaysPeriodicityError(FieldError):
    message = _("length_days can't be set for ALWAYS periodicity.")


class SameDayWindowTimesError(FieldError):
    message = _("A window that closes on the day it opens needs end_time after start_time.")


class ExtendedScheduleNotEnabledError(FieldError):
    message = _("Repeating every N, several weekdays and windows of 24 hours or more are not enabled yet.")
