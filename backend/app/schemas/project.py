import ipaddress
import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.enums import ServerRole
from app.schemas.inventory import _check_hostname, _SSH_USER
from app.services import existing


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class StageIn(Strict):
    name: str = Field(min_length=1, max_length=64)
    is_production: bool = False


class StageUpdate(Strict):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    is_production: bool | None = None
    position: int | None = Field(default=None, ge=0, le=1000)


class StageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    position: int
    is_production: bool
    setup_count: int = 0


class ProjectIn(Strict):
    name: str = Field(min_length=2, max_length=255)
    description: str | None = Field(default=None, max_length=5000)
    # None = Launchpad's default stages (Production, UAT, Staging, Development).
    stages: list[StageIn] | None = Field(default=None, max_length=20)

    @field_validator("stages")
    @classmethod
    def _unique(cls, v: list[StageIn] | None) -> list[StageIn] | None:
        if v is not None and len({s.name.lower() for s in v}) != len(v):
            raise ValueError("stage names must be different")
        return v


class ProjectUpdate(Strict):
    name: str | None = Field(default=None, min_length=2, max_length=255)
    description: str | None = Field(default=None, max_length=5000)


class ProjectOut(BaseModel):
    id: uuid.UUID
    client_id: uuid.UUID
    name: str
    description: str | None
    created_at: datetime
    stages: list[StageOut]
    setup_count: int = 0


class ExistingServer(Strict):
    hostname: str
    public_ip: str | None = None
    private_ip: str | None = None
    ssh_port: int = Field(default=22, ge=1, le=65535)
    ssh_user: str = "ubuntu"
    roles: list[ServerRole] = Field(min_length=1)

    @field_validator("hostname")
    @classmethod
    def _hostname(cls, v: str) -> str:
        return _check_hostname(v, require_dot=False)

    @field_validator("public_ip", "private_ip")
    @classmethod
    def _ip(cls, v: str | None) -> str | None:
        if not v:
            return None
        try:
            return str(ipaddress.ip_address(v))
        except ValueError:
            raise ValueError(f"'{v}' is not a valid IP address") from None

    @field_validator("ssh_user")
    @classmethod
    def _ssh_user(cls, v: str) -> str:
        if not _SSH_USER.match(v):
            raise ValueError("not a valid Linux user name")
        return v

    @model_validator(mode="after")
    def _address(self):
        if not self.public_ip and not self.private_ip and "." not in self.hostname:
            raise ValueError("give an IP address, or a hostname Launchpad can resolve")
        return self


class ExistingSetupIn(Strict):
    """A client's running setup to monitor. Nothing on its servers is changed except the agent."""

    client_id: uuid.UUID
    project_id: uuid.UUID
    stage_id: uuid.UUID
    name: str = Field(min_length=2, max_length=255)
    site_name: str
    # Blank = let the scan find it (works when the server has a single bench).
    bench_user: str | None = None
    bench_path: str | None = None
    backup_frequency: Literal["twice_daily", "daily", "weekly"] = "daily"
    servers: list[ExistingServer] = Field(min_length=1, max_length=20)

    @field_validator("site_name")
    @classmethod
    def _site(cls, v: str) -> str:
        return _check_hostname(v, require_dot=False)

    @field_validator("bench_user", "bench_path", mode="before")
    @classmethod
    def _blank(cls, v):
        return (v or "").strip() or None

    @field_validator("bench_user")
    @classmethod
    def _user(cls, v: str | None) -> str | None:
        if v is not None and not existing.valid_bench_user(v):
            raise ValueError("not a valid Linux user name")
        return v

    @field_validator("bench_path")
    @classmethod
    def _path(cls, v: str | None) -> str | None:
        if v is not None and not existing.valid_bench_path(v):
            raise ValueError("must be an absolute path such as /home/frappe/frappe-bench (letters, digits, . _ - /)")
        return v.rstrip("/") if v else v

    @model_validator(mode="after")
    def _layout(self):
        names = [s.hostname for s in self.servers]
        if len(set(names)) != len(names):
            raise ValueError("server hostnames must be different")
        if not any(ServerRole.app in s.roles for s in self.servers):
            raise ValueError("at least one server must have the app role (it runs the bench)")
        return self


class AssignmentIn(Strict):
    """Move a deployment or existing setup to a project stage; for existing setups also the bench."""

    project_id: uuid.UUID | None = None
    stage_id: uuid.UUID | None = None
    bench_user: str | None = None
    bench_path: str | None = None

    @field_validator("bench_user", "bench_path", mode="before")
    @classmethod
    def _blank(cls, v):
        return (v or "").strip() or None

    @field_validator("bench_user")
    @classmethod
    def _user(cls, v: str | None) -> str | None:
        if v is not None and not existing.valid_bench_user(v):
            raise ValueError("not a valid Linux user name")
        return v

    @field_validator("bench_path")
    @classmethod
    def _path(cls, v: str | None) -> str | None:
        if v is not None and not existing.valid_bench_path(v):
            raise ValueError("must be an absolute path such as /home/frappe/frappe-bench")
        return v.rstrip("/") if v else v

