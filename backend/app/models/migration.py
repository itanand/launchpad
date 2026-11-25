"""Site migration onto Launchpad (Phase 15, docs/decisions.md D28)."""

import uuid

from sqlalchemy import JSON, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, Timestamps, UUIDPk


class SiteMigration(UUIDPk, Timestamps, Base):
    """Moves one site, with its data, from a source onto a target setup Launchpad built (or scanned).

    Source: another setup of the same client (`setup`), or backup files the client put in their own S3 bucket (`s3`).
    The runs (check, migration, rollback) are Runs on the target deployment, with `params.migration_id`."""

    __tablename__ = "site_migrations"

    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(255))
    target_deployment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("deployments.id", ondelete="CASCADE"), index=True)
    target_site: Mapped[str] = mapped_column(String(255))
    source_kind: Mapped[str] = mapped_column(String(16))  # setup | s3
    source_deployment_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("deployments.id", ondelete="SET NULL"), index=True)
    source_site: Mapped[str | None] = mapped_column(String(255))
    transfer: Mapped[str] = mapped_column(String(16), default="direct")  # direct | s3
    # Non-secret settings: s3 {bucket, region, endpoint_url, prefix, names}, declared {frappe_version, apps},
    # source_address. S3 keys entered for this migration are Secrets named migration:<id>:...
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    # migration, or upgrade (target on a newer major version: Phase 16 needs a trial first).
    purpose: Mapped[str] = mapped_column(String(16), default="migration", server_default="migration")
    # draft, ready, blocked, migrating, trial_done, migrated, failed, rolled_back
    status: Mapped[str] = mapped_column(String(32), default="draft", server_default="draft", index=True)
    check_result: Mapped[dict | None] = mapped_column(JSON)
    # Cutover checklist ticks: {item_id: {done, by, at, note}}
    cutover: Mapped[dict] = mapped_column(JSON, default=dict)
    notes: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    client: Mapped["Client"] = relationship()  # noqa: F821
    target: Mapped["Deployment"] = relationship(foreign_keys=[target_deployment_id])  # noqa: F821
    source: Mapped["Deployment | None"] = relationship(foreign_keys=[source_deployment_id])  # noqa: F821
