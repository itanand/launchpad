"""Deployment inventory: what the wizard collects and what YAML/CSV uploads must match.

Field-level rules live on the models. Cross-field rules (tier layout, resources,
uniqueness) live in app.services.inventory so they can produce clear, located messages.
"""

import ipaddress
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

from app.core import standards
from app.models.enums import Environment, ServerRole

_HOST_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
_APP_NAME = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_SSH_USER = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
_GIT_BRANCH = re.compile(r"^(?!/)(?!.*\.\.)[A-Za-z0-9._/-]{1,100}(?<!/)$")
_REPO_URL = re.compile(r"^(https://[^\s/]+/\S+|git@[^\s:]+:\S+)$")


def _check_hostname(value: str, *, require_dot: bool) -> str:
    value = value.strip().lower().rstrip(".")
    if not value or len(value) > 253:
        raise ValueError("must be 1–253 characters")
    labels = value.split(".")
    if require_dot and len(labels) < 2:
        raise ValueError("must be a full domain name, e.g. erp.client.com")
    for label in labels:
        if not _HOST_LABEL.match(label):
            raise ValueError(
                f"'{label}' is not valid: use letters, digits and hyphens, not starting or ending with a hyphen"
            )
    return value


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class AppSpec(Strict):
    name: str = Field(description="erpnext, hrms, or the custom app's Python package name")
    repo: str | None = None
    branch: str | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.lower()
        if not _APP_NAME.match(v):
            raise ValueError("app name must be lowercase letters, digits and underscores, starting with a letter")
        if v == "frappe":
            raise ValueError("frappe is always installed; don't list it")
        return v

    @field_validator("repo")
    @classmethod
    def _repo(cls, v: str | None) -> str | None:
        if v and not _REPO_URL.match(v):
            raise ValueError("repo must be an https:// or git@host:org/repo URL")
        return v or None

    @field_validator("branch")
    @classmethod
    def _branch(cls, v: str | None) -> str | None:
        if v and not _GIT_BRANCH.match(v):
            raise ValueError("branch name is not valid")
        return v or None

    @model_validator(mode="after")
    def _custom_needs_repo(self):
        if self.name not in standards.KNOWN_APPS and not (self.repo and self.branch):
            raise ValueError(f"custom app '{self.name}' needs both a repo URL and a branch")
        return self


BackupFrequency = Literal["daily", "twice_daily", "weekly"]


class BackupSettings(Strict):
    """Non-secret backup settings. Target is S3 (docs/decisions.md)."""

    enabled: bool = True
    frequency: BackupFrequency = "daily"
    # Decided 2026-11-05: daily at 02:00 server time, 7 days on the server, 30 days in S3.
    retention_days: int = Field(default=30, ge=1, le=365, description="Days kept in S3")
    local_retention_days: int = Field(default=7, ge=1, le=90, description="Days kept on the server")
    s3_bucket: str | None = None
    s3_region: str | None = None
    # For S3-compatible storage (e.g. Wasabi, MinIO). Empty = AWS S3.
    s3_endpoint_url: str | None = None
    s3_prefix: str | None = None

    @field_validator("s3_bucket")
    @classmethod
    def _bucket(cls, v: str | None) -> str | None:
        if v and not re.match(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$", v):
            raise ValueError("S3 bucket names are 3–63 lowercase letters, digits, dots and hyphens")
        return v or None

    @field_validator("s3_endpoint_url")
    @classmethod
    def _endpoint(cls, v: str | None) -> str | None:
        if v and not v.startswith("https://"):
            raise ValueError("endpoint must start with https://")
        return v or None


class BackupCredentials(Strict):
    """Write-only. Stored encrypted as Secrets; never returned."""

    access_key_id: SecretStr
    secret_access_key: SecretStr


class ServerSpec(Strict):
    hostname: str
    public_ip: str | None = None
    private_ip: str | None = None
    ssh_port: int = Field(default=22, ge=1, le=65535)
    ssh_user: str = standards.DEFAULT_SSH_USER
    roles: list[ServerRole] = Field(min_length=1)
    vcpu: int = Field(ge=1, le=1024)
    ram_gb: int = Field(ge=1, le=16384)
    disk_gb: int = Field(ge=1, le=1_000_000)
    environment: Environment = Environment.staging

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

    @field_validator("roles")
    @classmethod
    def _roles(cls, v: list[ServerRole]) -> list[ServerRole]:
        if len(set(v)) != len(v):
            raise ValueError("roles must not repeat")
        order = list(ServerRole)
        return sorted(v, key=order.index)

    @model_validator(mode="after")
    def _ips(self):
        if not self.public_ip and not self.private_ip:
            raise ValueError("needs a public or private IP so Launchpad can reach it over SSH")
        if self.private_ip and not ipaddress.ip_address(self.private_ip).is_private:
            raise ValueError(f"private_ip {self.private_ip} is a public address")
        return self


class DeploymentSpec(Strict):
    """Everything about a deployment except secrets. Upload format (YAML) matches this."""

    name: str = Field(min_length=1, max_length=255)
    site_name: str
    frappe_version: str
    apps: list[AppSpec] = Field(default_factory=lambda: [AppSpec(name="erpnext")])
    ssl_enabled: bool = True
    ssl_email: str | None = None
    backup: BackupSettings = Field(default_factory=BackupSettings)
    tier: Literal[1, 2, 3]
    servers: list[ServerSpec] = Field(min_length=1, max_length=20)

    @field_validator("site_name")
    @classmethod
    def _site(cls, v: str) -> str:
        return _check_hostname(v, require_dot=True)

    @field_validator("frappe_version")
    @classmethod
    def _version(cls, v: str) -> str:
        v = v.strip().lower()
        supported = standards.frappe_versions()
        if v not in supported:
            raise ValueError(f"'{v}' is not supported. Choose one of: {', '.join(supported)}")
        return v

    @field_validator("ssl_email")
    @classmethod
    def _email(cls, v: str | None) -> str | None:
        if v and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", v):
            raise ValueError("not a valid email address")
        return v or None


class DeploymentCreate(DeploymentSpec):
    client_id: str
    backup_credentials: BackupCredentials | None = None


class Issue(BaseModel):
    loc: str
    message: str


class ValidationResult(BaseModel):
    valid: bool
    errors: list[Issue] = []
    warnings: list[Issue] = []
