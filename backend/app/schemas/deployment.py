import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.models.enums import DeploymentStatus, Environment
from app.schemas.inventory import AppSpec, BackupSettings


class ServerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    hostname: str
    public_ip: str | None
    private_ip: str | None
    ssh_port: int
    ssh_user: str
    roles: list[str]
    vcpu: int | None
    ram_gb: int | None
    disk_gb: int | None
    environment: Environment
    os_name: str | None
    os_version: str | None
    provider: str | None = None
    region: str | None = None
    instance_type: str | None = None
    monthly_cost_usd: float | None = None


class DeploymentSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    client_id: uuid.UUID
    client_name: str
    name: str
    site_name: str
    frappe_version: str
    tier: int
    status: DeploymentStatus
    server_count: int
    is_production: bool
    created_at: datetime
    # install = set up by Launchpad; existing = a client's running setup, monitored only.
    kind: str = "install"
    project_id: uuid.UUID | None = None
    project_name: str | None = None
    stage_id: uuid.UUID | None = None
    stage_name: str | None = None


class DeploymentOut(DeploymentSummary):
    apps: list[AppSpec]
    ssl_enabled: bool
    ssl_email: str | None
    backup: BackupSettings
    has_backup_credentials: bool
    servers: list[ServerOut]
    bench_user: str | None = None
    bench_path: str | None = None
    # Phase 16: the first bench's deployment when this is a second bench on its server; sites added later.
    host_deployment_id: uuid.UUID | None = None
    extra_sites: list[dict] = []
    discovery: dict | None = None
