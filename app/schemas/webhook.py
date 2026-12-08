import uuid
from datetime import datetime
from typing import Annotated, Any, Literal, get_args

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.schemas.text import SafeText

EventType = Literal["document.processed", "document.shared", "document.share_revoked"]
DeliveryStatus = Literal["pending", "success", "failed"]


def remove_duplicates(events: list[EventType]) -> list[EventType]:
    return list(dict.fromkeys(events))


Url = Annotated[SafeText, Field(min_length=1, max_length=2048)]
Events = Annotated[
    list[EventType], Field(min_length=1), AfterValidator(remove_duplicates)
]


class WebhookCreate(BaseModel):
    url: Url
    events: Events = list(get_args(EventType))


class WebhookUpdate(BaseModel):
    """Values left out stay the same."""

    url: Url | None = None
    events: Events | None = None
    is_active: bool | None = None


class WebhookRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    url: str
    events: list[str]
    is_active: bool
    disabled_reason: str | None
    consecutive_failures: int
    created_at: datetime
    updated_at: datetime


class WebhookWithSecret(WebhookRead):
    """Only for the responses to creating a webhook and rotating its secret."""

    secret: str


class DeliveryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    event_id: uuid.UUID
    event_type: str
    status: DeliveryStatus
    attempt_count: int
    next_attempt_at: datetime | None
    last_status_code: int | None
    last_error: str | None
    created_at: datetime
    delivered_at: datetime | None


class DeliveryDetail(DeliveryRead):
    payload: dict[str, Any]


class DeliveryList(BaseModel):
    items: list[DeliveryRead]
    total: int
    limit: int
    offset: int


class DeliveryQueued(BaseModel):
    delivery_id: uuid.UUID
