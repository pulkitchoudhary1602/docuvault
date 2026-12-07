import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, EmailStr

from app.models import DocumentShare

Permission = Literal["view", "edit"]


class ShareCreate(BaseModel):
    email: EmailStr
    permission: Permission


class ShareRead(BaseModel):
    user_id: uuid.UUID
    email: EmailStr
    permission: Permission
    created_at: datetime

    @classmethod
    def from_share(cls, share: DocumentShare) -> "ShareRead":
        return cls(
            user_id=share.user_id,
            email=share.user.email,
            permission=share.permission,
            created_at=share.created_at,
        )
