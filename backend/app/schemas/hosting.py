"""Request bodies for app hosting (Phase 18). Field rules here; cross-record rules (domain and port clashes,
prepared server) are in app/services/hosting.py."""

import ipaddress
import re
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.inventory import _check_hostname
from app.schemas.project import ExistingServer

PLATFORMS = ("static", "react", "nextjs", "node", "python", "dockerfile")
APP_NAME = re.compile(r"^[a-z][a-z0-9-]{1,38}[a-z0-9]$")
# https://host/org/repo(.git) or git@host:org/repo.git (ssh://git@host/org/repo.git too).
REPO_HTTPS = re.compile(r"^https://[A-Za-z0-9.-]+(:\d+)?/[A-Za-z0-9._~/-]+$")
REPO_SSH = re.compile(r"^(ssh://)?git@[A-Za-z0-9.-]+[:/][A-Za-z0-9._~/-]+$")
BRANCH = re.compile(r"^(?!/)(?!.*\.\.)(?!.*//)[A-Za-z0-9._/-]{1,200}(?<!/)(?<!\.lock)$")
ROOT_DIR = re.compile(r"^[A-Za-z0-9._/-]{0,200}$")
ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
HEALTH_PATH = re.compile(r"^/[A-Za-z0-9._~/?=&%-]{0,200}$")
# Variables Launchpad sets itself.
RESERVED_KEYS = {"PORT", "HOSTNAME"}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class HostingServerIn(ExistingServer):
    vcpu: int | None = Field(default=None, ge=1, le=1024)
    ram_gb: int | None = Field(default=None, ge=1, le=16384)
    disk_gb: int | None = Field(default=None, ge=1, le=1_000_000)
    provider: str | None = Field(default=None, max_length=32)
    monthly_cost_usd: float | None = Field(default=None, ge=0)

    @field_validator("roles")
    @classmethod
    def _only_hosting(cls, v):
        if [r.value for r in v] != ["hosting"]:
            raise ValueError("hosting servers have only the hosting role (never shared with a Frappe bench)")
        return v


class HostingSetupIn(Strict):
    """A group of hosting servers for one client, project and stage."""

    client_id: uuid.UUID
    project_id: uuid.UUID
    stage_id: uuid.UUID
    name: str = Field(min_length=2, max_length=120)
    acme_email: str | None = Field(default=None, max_length=255)  # Let's Encrypt account e-mail
    servers: list[HostingServerIn] = Field(min_length=1, max_length=20)

    @model_validator(mode="before")
    @classmethod
    def _default_role(cls, data):
        if isinstance(data, dict):
            for s in data.get("servers") or []:
                if isinstance(s, dict):
                    s.setdefault("roles", ["hosting"])
        return data

    @model_validator(mode="after")
    def _names(self):
        names = [s.hostname for s in self.servers]
        if len(set(names)) != len(names):
            raise ValueError("server hostnames must be different")
        return self


def _clean_command(v: str | None) -> str | None:
    v = (v or "").strip()
    if not v:
        return None
    if "\n" in v or "\r" in v or "\x00" in v:
        raise ValueError("must be a single line (join several commands with &&)")
    return v


class AppIn(Strict):
    """An app on a hosting server. Commands run inside the app's container only (build stage or start)."""

    server_id: uuid.UUID
    name: str
    repo_url: str = Field(max_length=512)
    branch: str = "main"
    platform: Literal["static", "react", "nextjs", "node", "python", "dockerfile"]
    root_dir: str = ""
    install_command: str | None = Field(default=None, max_length=500)
    build_command: str | None = Field(default=None, max_length=500)
    start_command: str | None = Field(default=None, max_length=500)
    output_dir: str | None = Field(default=None, max_length=255)
    runtime_version: str | None = Field(default=None, max_length=16)
    container_port: int | None = Field(default=None, ge=1, le=65535)
    domains: list[str] = Field(min_length=1, max_length=10)
    cpu_limit: float = Field(default=1.0, ge=0.1, le=64)
    memory_mb: int = Field(default=512, ge=64, le=262144)
    health_path: str = "/"
    auto_deploy: bool = False
    previews_enabled: bool = False
    preview_domain: str | None = None
    # Phase 20D
    code_checks: bool = True
    dast_enabled: bool = False

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not APP_NAME.match(v):
            raise ValueError("3-40 characters: lowercase letters, digits and hyphens, starting with a letter")
        return v

    @field_validator("repo_url")
    @classmethod
    def _repo(cls, v: str) -> str:
        if not (REPO_HTTPS.match(v) or REPO_SSH.match(v)) or ".." in v:
            raise ValueError("use https://host/org/repo(.git) for public repos or git@host:org/repo.git for private ones")
        return v

    @field_validator("branch")
    @classmethod
    def _branch(cls, v: str) -> str:
        if not BRANCH.match(v):
            raise ValueError("not a valid git branch name")
        return v

    @field_validator("root_dir", "output_dir")
    @classmethod
    def _rel_path(cls, v: str | None) -> str | None:
        v = (v or "").strip().strip("/")
        if not ROOT_DIR.match(v) or ".." in v.split("/"):
            raise ValueError("a folder inside the repo, such as apps/web (letters, digits, . _ - /)")
        return v

    @field_validator("install_command", "build_command", "start_command")
    @classmethod
    def _command(cls, v: str | None) -> str | None:
        return _clean_command(v)

    @field_validator("runtime_version")
    @classmethod
    def _version(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        if v and not re.match(r"^\d{1,2}(\.\d{1,2})?$", v):
            raise ValueError("a version such as 20 or 3.12")
        return v or None

    @field_validator("domains")
    @classmethod
    def _domains(cls, v: list[str]) -> list[str]:
        out = []
        for d in v:
            d = d.strip().lower().rstrip(".")
            try:
                ipaddress.ip_address(d)
                raise ValueError(f"{d}: use a domain name, not an IP address")
            except ValueError as exc:
                if "use a domain" in str(exc):
                    raise
            out.append(_check_hostname(d, require_dot=True))
        if len(set(out)) != len(out):
            raise ValueError("domains must not repeat")
        return out

    @field_validator("health_path")
    @classmethod
    def _health(cls, v: str) -> str:
        if not HEALTH_PATH.match(v or ""):
            raise ValueError("a path starting with /, such as /health")
        return v

    @field_validator("preview_domain")
    @classmethod
    def _preview_domain(cls, v: str | None) -> str | None:
        v = (v or "").strip().lower().lstrip("*.").rstrip(".")
        return _check_hostname(v, require_dot=True) if v else None

    @model_validator(mode="after")
    def _previews(self):
        if self.previews_enabled and not self.preview_domain:
            raise ValueError("previews need a wildcard domain, such as preview.example.com (DNS *.preview.example.com -> the server)")
        return self


class AppUpdate(AppIn):
    server_id: uuid.UUID | None = None  # an app can't move servers; ignored if given and the same


class EnvEntry(Strict):
    key: str
    value: str | None = None  # None = keep the stored value
    build_time: bool = False

    @field_validator("key")
    @classmethod
    def _key(cls, v: str) -> str:
        if not ENV_KEY.match(v):
            raise ValueError(f"{v}: letters, digits and _ only, not starting with a digit")
        if v.upper() in RESERVED_KEYS:
            raise ValueError(f"{v} is set by Launchpad")
        return v

    @field_validator("value")
    @classmethod
    def _value(cls, v: str | None) -> str | None:
        if v is not None and ("\n" in v or "\r" in v or "\x00" in v):
            raise ValueError("values must be a single line")
        if v is not None and len(v) > 32768:
            raise ValueError("value too long (32 KB max)")
        return v


class EnvIn(Strict):
    """Replace the app's variables. Entries without a value keep their stored value; missing keys are removed."""

    entries: list[EnvEntry] = Field(default_factory=list, max_length=300)
    dotenv: str | None = Field(default=None, max_length=500_000)  # pasted .env, merged after entries

    @model_validator(mode="after")
    def _unique(self):
        keys = [e.key for e in self.entries]
        if len(set(keys)) != len(keys):
            raise ValueError("variable names must not repeat")
        return self


class DeployIn(Strict):
    branch: str | None = None  # default: the app's branch

    @field_validator("branch")
    @classmethod
    def _branch(cls, v: str | None) -> str | None:
        if v and not BRANCH.match(v):
            raise ValueError("not a valid git branch name")
        return v or None


class ActionIn(Strict):
    action: Literal["restart", "stop", "start", "logs", "remove"]
    lines: int = Field(default=200, ge=10, le=2000)
    remove_data: bool = False
    confirm: str | None = None  # remove: the app's name


class AddonIn(Strict):
    kind: Literal["postgres", "redis"]


class PreviewIn(Strict):
    branch: str

    @field_validator("branch")
    @classmethod
    def _branch(cls, v: str) -> str:
        if not BRANCH.match(v):
            raise ValueError("not a valid git branch name")
        return v
