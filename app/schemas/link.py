from datetime import datetime

from pydantic import BaseModel, ConfigDict


class LinkRead(BaseModel):
    enabled: bool
    token: str | None


class PublicDocument(BaseModel):
    """What anyone with the link may know. Think twice before adding fields."""

    model_config = ConfigDict(from_attributes=True)

    filename: str
    content_type: str
    size_bytes: int
    created_at: datetime
