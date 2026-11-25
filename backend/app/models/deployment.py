import uuid

from sqlalchemy import JSON, Boolean, CheckConstraint, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, Timestamps, UUIDPk, str_enum
from app.models.enums import DeploymentStatus


class Deployment(UUIDPk, Timestamps, Base):
    __tablename__ = "deployments"
    __table_args__ = (
        CheckConstraint("tier IN (1, 2, 3)", name="tier_valid"),
        CheckConstraint("kind IN ('install', 'existing', 'hosting')", name="kind_valid"),
    )

    client_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("clients.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(255))
    site_name: Mapped[str] = mapped_column(String(255))
    frappe_version: Mapped[str] = mapped_column(String(32))
    tier: Mapped[int] = mapped_column(Integer)
    # e.g. [{"name": "erpnext"}, {"name": "custom", "repo": "...", "branch": "main"}]
    apps: Mapped[list] = mapped_column(JSON, default=list)
    ssl_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    ssl_email: Mapped[str | None] = mapped_column(String(255))
    # Non-secret backup settings (schedule, retention, target). Keys live in Secret.
    backup_config: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[DeploymentStatus] = mapped_column(
        str_enum(DeploymentStatus, "deployment_status"), default=DeploymentStatus.draft
    )
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    # install = Launchpad sets the servers up; existing = a client's running setup that Launchpad
    # only monitors. Existing setups never run the install roles: only the agent-only playbook.
    # hosting = hosting servers for web apps (Phase 18): only the hosting playbooks, never a Frappe role.
    kind: Mapped[str] = mapped_column(String(16), default="install", server_default="install")
    project_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"), index=True)
    stage_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("project_stages.id", ondelete="SET NULL"), index=True)
    # Existing setups: where the bench is and who owns it (None = Launchpad's standard frappe / frappe-bench).
    bench_user: Mapped[str | None] = mapped_column(String(64))
    bench_path: Mapped[str | None] = mapped_column(String(255))
    # Existing setups: what the last read-only scan found (benches, sites, ports, free bench name).
    discovery: Mapped[dict | None] = mapped_column(JSON)
    # Phase 16: a second bench on the same server as `host_deployment_id` (shared-server mode). Its own bench
    # directory (bench_path) and site; nginx, Redis and MariaDB of the server are shared.
    host_deployment_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("deployments.id", ondelete="SET NULL"), index=True)
    # Phase 16: more sites added to this bench after the install: [{site_name, apps, ssl, created_at, cert}]
    extra_sites: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")

    client: Mapped["Client"] = relationship(back_populates="deployments")  # noqa: F821
    project: Mapped["Project | None"] = relationship()  # noqa: F821
    stage: Mapped["ProjectStage | None"] = relationship()  # noqa: F821
    servers: Mapped[list["Server"]] = relationship(  # noqa: F821
        back_populates="deployment", cascade="all, delete-orphan"
    )
    runs: Mapped[list["Run"]] = relationship(  # noqa: F821
        back_populates="deployment", cascade="all, delete-orphan"
    )
