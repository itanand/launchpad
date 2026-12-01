import uuid
from datetime import datetime

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPk, utcnow


class FrappeBench(UUIDPk, Timestamps, Base):
    """Latest Frappe probe of one bench (on the primary app server): RQ queues, workers, jobs."""

    __tablename__ = "frappe_benches"

    server_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("servers.id", ondelete="CASCADE"), unique=True)
    deployment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("deployments.id", ondelete="CASCADE"), index=True)
    collected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    probe_version: Mapped[str | None] = mapped_column(String(32))
    queues: Mapped[list] = mapped_column(JSON, default=list)        # [{name, queued, running, failed}]
    workers: Mapped[list] = mapped_column(JSON, default=list)       # [{name, state, queues, current_job, last_heartbeat}]
    failed_jobs: Mapped[list] = mapped_column(JSON, default=list)   # latest failed RQ jobs (metadata only)
    long_running: Mapped[list] = mapped_column(JSON, default=list)  # running longer than the probe's threshold
    errors: Mapped[list] = mapped_column(JSON, default=list)        # probe errors


class FrappeSite(UUIDPk, Timestamps, Base):
    """A site discovered on a deployment's bench, with its latest probe data."""

    __tablename__ = "frappe_sites"
    __table_args__ = (UniqueConstraint("deployment_id", "site_name", name="uq_frappe_sites_deployment_site"),)

    deployment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("deployments.id", ondelete="CASCADE"), index=True)
    server_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("servers.id", ondelete="SET NULL"))
    site_name: Mapped[str] = mapped_column(String(255))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    collected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    apps: Mapped[list] = mapped_column(JSON, default=list)          # [{app, version, branch}]
    frappe_version: Mapped[str | None] = mapped_column(String(64))
    erpnext_version: Mapped[str | None] = mapped_column(String(64))
    scheduler: Mapped[dict] = mapped_column(JSON, default=dict)     # {disabled, inactive, last_run_at, maintenance_mode, paused}
    error_log: Mapped[dict] = mapped_column(JSON, default=dict)     # {last_hour, last_day, latest: [...]}
    scheduled_job_failures: Mapped[dict] = mapped_column(JSON, default=dict)
    errors: Mapped[list] = mapped_column(JSON, default=list)        # probe errors for this site
    backup_info: Mapped[dict] = mapped_column(JSON, default=dict)   # {local_bytes, local_count, offsite, checker, last_run}
    last_restore_test: Mapped[dict] = mapped_column(JSON, default=dict)  # {run_id, at, ok, backup, detail}
    # Phase 21 (probe 1.3.0): {users, active_users_30d, db_bytes, files_bytes}
    usage: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")


class FrappeSample(Base):
    """Per-probe numbers for history (kept like raw metric samples)."""

    __tablename__ = "frappe_samples"
    __table_args__ = (Index("ix_frappe_samples_server_collected", "server_id", "collected_at"),)

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    server_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("servers.id", ondelete="CASCADE"))
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    queued: Mapped[int] = mapped_column(Integer, default=0)
    running: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    workers: Mapped[int] = mapped_column(Integer, default=0)
    busy_workers: Mapped[int] = mapped_column(Integer, default=0)
    long_running: Mapped[int] = mapped_column(Integer, default=0)
    errors_last_hour: Mapped[int] = mapped_column(Integer, default=0)


class FrappeBackup(UUIDPk, Base):
    """One backup file seen on a site: size and age over time, integrity, offsite copy."""

    __tablename__ = "frappe_backups"
    __table_args__ = (
        UniqueConstraint("site_id", "name", name="uq_frappe_backups_site_name"),
        Index("ix_frappe_backups_site_taken", "site_id", "taken_at"),
    )

    site_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("frappe_sites.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(255))
    kind: Mapped[str] = mapped_column(String(16))                   # database, public_files, private_files, config
    partial: Mapped[bool] = mapped_column(Boolean, default=False)
    encrypted: Mapped[bool] = mapped_column(Boolean, default=False)
    taken_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # the file's modification time, not its name (site-local)
    bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    integrity: Mapped[str] = mapped_column(String(16), default="pending")  # pending, ok, warn, failed, skipped
    integrity_detail: Mapped[str | None] = mapped_column(Text)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stats: Mapped[dict] = mapped_column(JSON, default=dict)         # {uncompressed_bytes, tables, files}
    offsite: Mapped[str] = mapped_column(String(16), default="unknown")  # not_configured, unknown, confirmed, missing, mismatch
    local_present: Mapped[bool] = mapped_column(Boolean, default=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FrappeVersionEvent(UUIDPk, Base):
    """An app version change seen on a site (installs, upgrades, removals). Kept indefinitely."""

    __tablename__ = "frappe_version_events"

    site_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("frappe_sites.id", ondelete="CASCADE"), index=True)
    app: Mapped[str] = mapped_column(String(64))
    old_version: Mapped[str | None] = mapped_column(String(64))
    new_version: Mapped[str | None] = mapped_column(String(64))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    note: Mapped[str | None] = mapped_column(Text)
