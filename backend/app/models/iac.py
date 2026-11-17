import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, Timestamps, UUIDPk


class CloudAccount(UUIDPk, Timestamps, Base):
    """A client's cloud account that Launchpad may build infrastructure in (Phase 13).

    `auth` holds the non-secret identifiers (tenant/subscription/project ids, access key id); the
    secret part (AWS secret key, Azure client secret, GCP key JSON) is an encrypted Secret named
    `cloud_account:<id>`. `state` points at the Terraform state bucket in the client's own account.
    """

    __tablename__ = "cloud_accounts"
    __table_args__ = (UniqueConstraint("client_id", "name", name="uq_cloud_accounts_client_name"),)

    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str] = mapped_column(String(16))  # aws | azure | gcp
    name: Mapped[str] = mapped_column(String(64))
    default_region: Mapped[str] = mapped_column(String(64))
    auth: Mapped[dict] = mapped_column(JSON, default=dict)
    state: Mapped[dict] = mapped_column(JSON, default=dict)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class InfraStack(UUIDPk, Timestamps, Base):
    """Servers for one Frappe tier, built by Terraform in a client's cloud account."""

    __tablename__ = "infra_stacks"
    __table_args__ = (UniqueConstraint("client_id", "name", name="uq_infra_stacks_client_name"),)

    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), index=True)
    cloud_account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cloud_accounts.id", ondelete="RESTRICT"), index=True)
    deployment_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("deployments.id", ondelete="SET NULL"), unique=True)
    name: Mapped[str] = mapped_column(String(32))
    provider: Mapped[str] = mapped_column(String(16))
    region: Mapped[str] = mapped_column(String(64))
    tier: Mapped[int]
    environment: Mapped[str] = mapped_column(String(16))  # production | staging | development
    spec: Mapped[dict] = mapped_column(JSON, default=dict)
    # draft | planned | applying | applied | failed | destroying | destroyed
    status: Mapped[str] = mapped_column(String(16), default="draft")
    state_key: Mapped[str] = mapped_column(String(255))  # fixed at creation, never reused
    outputs: Mapped[dict] = mapped_column(JSON, default=dict)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    account: Mapped[CloudAccount] = relationship()
    runs: Mapped[list["InfraRun"]] = relationship(back_populates="stack", cascade="all, delete-orphan",
                                                  order_by="InfraRun.created_at.desc()")


class InfraRun(UUIDPk, Timestamps, Base):
    """terraform plan (kind=plan) or apply of an approved plan (kind=apply). mode: apply | destroy."""

    __tablename__ = "infra_runs"

    stack_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("infra_stacks.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    mode: Mapped[str] = mapped_column(String(16), default="apply")
    status: Mapped[str] = mapped_column(String(24), default="pending", index=True)  # RunStatus values
    phase: Mapped[str | None] = mapped_column(String(32))  # init | plan | apply | outputs
    requested_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    approved_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    plan_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("infra_runs.id", ondelete="SET NULL"))
    spec_hash: Mapped[str | None] = mapped_column(String(64))  # what was planned; approval refuses if it changed
    plan_blob: Mapped[str | None] = mapped_column(Text)  # the saved plan file, encrypted; cleared after use
    changes: Mapped[dict] = mapped_column(JSON, default=dict)  # {summary: {add, change, destroy, replace}, resources: [...]}
    log: Mapped[str] = mapped_column(Text, default="")  # masked
    error_summary: Mapped[str | None] = mapped_column(Text)
    celery_task_id: Mapped[str | None] = mapped_column(String(255))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    stack: Mapped[InfraStack] = relationship(back_populates="runs")
