import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.schemas.text import SafeText


class UserCreate(BaseModel):
    email: EmailStr
    password: SafeText = Field(min_length=8, max_length=128)
    invite_code: SafeText | None = Field(default=None, max_length=256)


class RegistrationInfo(BaseModel):
    invite_code_required: bool


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)  # build from a User model

    id: uuid.UUID
    email: EmailStr
    role: str
    created_at: datetime


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
