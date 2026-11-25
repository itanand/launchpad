import re
import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

_CODE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$")


class ClientBase(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=2, max_length=255)
    contact_name: str | None = Field(default=None, max_length=255)
    contact_email: EmailStr | None = None
    notes: str | None = Field(default=None, max_length=5000)

    @field_validator("contact_name", "notes", "contact_email", mode="before")
    @classmethod
    def _blank(cls, v):
        return v or None


class ClientCreate(ClientBase):
    # Short slug used in key comments and report names, e.g. "acme".
    code: str = Field(min_length=1, max_length=32)

    @field_validator("code")
    @classmethod
    def _code(cls, v: str) -> str:
        v = v.lower()
        if not _CODE.match(v):
            raise ValueError("code must be lowercase letters, digits and hyphens (e.g. acme or acme-india)")
        return v


class ClientUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=2, max_length=255)
    contact_name: str | None = None
    contact_email: EmailStr | None = None
    notes: str | None = None


class MaintenanceWindow(BaseModel):
    days: list[int] = Field(min_length=1, max_length=7)
    start: str = Field(max_length=5)
    minutes: int


class MaintenanceWindowsIn(BaseModel):
    timezone: str = Field(default="UTC", max_length=64)
    windows: list[MaintenanceWindow] = Field(default_factory=list, max_length=14)


class ClientOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    code: str
    contact_name: str | None
    contact_email: str | None
    notes: str | None
    created_at: datetime
    deployment_count: int = 0
    has_ssh_key: bool = False
    timezone: str = "UTC"
    maintenance_windows: list[dict] = Field(default_factory=list)


class SshKeyOut(BaseModel):
    exists: bool
    public_key: str | None = None
    fingerprint: str | None = None
    comment: str | None = None
    created_at: datetime | None = None
