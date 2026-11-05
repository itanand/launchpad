import uuid

from sqlalchemy import JSON, Float, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, Timestamps, UUIDPk, str_enum
from app.models.enums import Environment


class Server(UUIDPk, Timestamps, Base):
    __tablename__ = "servers"
    __table_args__ = (UniqueConstraint("deployment_id", "hostname", name="uq_servers_deployment_hostname"),)

    deployment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("deployments.id", ondelete="CASCADE"), index=True
    )
    hostname: Mapped[str] = mapped_column(String(255))
    public_ip: Mapped[str | None] = mapped_column(String(64))
    private_ip: Mapped[str | None] = mapped_column(String(64))
    ssh_port: Mapped[int] = mapped_column(Integer, default=22)
    ssh_user: Mapped[str] = mapped_column(String(64))
    # Subset of ServerRole values: ["web", "app", "db"]
    roles: Mapped[list] = mapped_column(JSON, default=list)
    vcpu: Mapped[int | None] = mapped_column(Integer)
    ram_gb: Mapped[int | None] = mapped_column(Integer)
    disk_gb: Mapped[int | None] = mapped_column(Integer)
    environment: Mapped[Environment] = mapped_column(
        str_enum(Environment, "server_environment"), default=Environment.staging
    )
    # Filled in by preflight.
    os_name: Mapped[str | None] = mapped_column(String(64))
    os_version: Mapped[str | None] = mapped_column(String(64))
    # Where it's hosted today (Phase 9 cost optimization). Entered by an engineer.
    provider: Mapped[str | None] = mapped_column(String(32))
    region: Mapped[str | None] = mapped_column(String(64))
    instance_type: Mapped[str | None] = mapped_column(String(64))
    monthly_cost_usd: Mapped[float | None] = mapped_column(Float)

    deployment: Mapped["Deployment"] = relationship(back_populates="servers")  # noqa: F821
