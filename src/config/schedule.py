from pydantic import BaseModel


class ScheduleSettings(BaseModel):
    # Accept schedules the original model can't hold: repeat every N, several weekdays, windows longer than a day.
    # Off until the apps that read them are released.
    extended_shapes: bool = False
