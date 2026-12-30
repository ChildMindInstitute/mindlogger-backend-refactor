import uuid
from typing import Annotated

from pydantic import Field, field_validator

from apps.activity_flows.domain.base import FlowBase
from apps.shared.domain import InternalModel
from apps.shared.domain.custom_validations import validate_name


class FlowItemCreate(InternalModel):
    activity_key: uuid.UUID


class PreparedFlowItemCreate(InternalModel):
    activity_flow_id: uuid.UUID
    activity_id: uuid.UUID


class FlowCreate(FlowBase, InternalModel):
    items: list[FlowItemCreate]
    is_hidden: bool = False
    extra_fields: Annotated[dict, Field(default_factory=dict)]

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return validate_name(value)
