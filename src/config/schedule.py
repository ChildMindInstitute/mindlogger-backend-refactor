from pydantic import BaseModel


class ScheduleSettings(BaseModel):
    # Accept schedules the original model can't hold: repeat every N, several weekdays, windows longer than a day.
    # Off until the apps that read them are released.
    extended_shapes: bool = False
    # Apps older than this get schedules they would misread as a ONCE event for the current or next window.
    # Unset: every client gets every schedule as stored. Set it to the first app release that reads weekdays,
    # interval and lengthDays.
    min_app_version_extended: str | None = None
