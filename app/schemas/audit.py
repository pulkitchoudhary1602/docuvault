import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ActivityRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    created_at: datetime
    action: str
    document_id: uuid.UUID
    filename: str = Field(validation_alias="document_filename")
    actor_email: str | None
    target_email: str | None
    details: dict[str, Any]


class ActivityList(BaseModel):
    items: list[ActivityRead]
    total: int
    limit: int
    offset: int
