import uuid
from datetime import datetime

from sqlalchemy import JSON, BigInteger, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, Timestamps, UUIDPk, utcnow


class MonitoringAgent(UUIDPk, Timestamps, Base):
    """The Launchpad agent on one server (Phase 10). One per server.

    The agent authenticates with its own token: only its SHA-256 is used for lookup here; the
    token itself is an encrypted Secret so Ansible can (re)install it. Rotating replaces the
    token; revoking stops the agent from reporting until it's registered again.
    """

    __tablename__ = "monitoring_agents"

    server_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("servers.id", ondelete="CASCADE"), unique=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    token_prefix: Mapped[str] = mapped_column(String(16))  # shown in the UI to tell tokens apart
    status: Mapped[str] = mapped_column(String(16), default="active")  # active | revoked
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_collection_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    last_ip: Mapped[str | None] = mapped_column(String(64))
    agent_version: Mapped[str | None] = mapped_column(String(32))
    reported_hostname: Mapped[str | None] = mapped_column(String(255))
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    server: Mapped["Server"] = relationship()  # noqa: F821


class MetricSample(Base):
    """One agent collection (raw, kept MONITORING_RAW_RETENTION_DAYS)."""

    __tablename__ = "metric_samples"
    __table_args__ = (Index("ix_metric_samples_server_collected", "server_id", "collected_at"),)

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    server_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("servers.id", ondelete="CASCADE"))
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    cpu_pct: Mapped[float | None] = mapped_column(Float)
    load1: Mapped[float | None] = mapped_column(Float)
    mem_used_pct: Mapped[float | None] = mapped_column(Float)
    mem_total_mb: Mapped[float | None] = mapped_column(Float)
    swap_used_pct: Mapped[float | None] = mapped_column(Float)
    disk_used_pct: Mapped[float | None] = mapped_column(Float)
    disk_total_gb: Mapped[float | None] = mapped_column(Float)
    net_rx_bps: Mapped[float | None] = mapped_column(Float)
    net_tx_bps: Mapped[float | None] = mapped_column(Float)
    # {"mariadb": {"up": true, "version": "..."}, "redis": {...}, "nginx": {...}, "supervisor": {...}}
    services: Mapped[dict] = mapped_column(JSON, default=dict)


class MetricRollup(Base):
    """Hourly averages/maxima per server (kept MONITORING_ROLLUP_RETENTION_DAYS)."""

    __tablename__ = "metric_rollups"
    __table_args__ = (UniqueConstraint("server_id", "hour", name="uq_metric_rollups_server_hour"),)

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    server_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("servers.id", ondelete="CASCADE"), index=True)
    hour: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    samples: Mapped[int] = mapped_column(Integer)
    cpu_avg: Mapped[float | None] = mapped_column(Float)
    cpu_max: Mapped[float | None] = mapped_column(Float)
    mem_avg: Mapped[float | None] = mapped_column(Float)
    mem_max: Mapped[float | None] = mapped_column(Float)
    disk_max: Mapped[float | None] = mapped_column(Float)
    net_rx_avg: Mapped[float | None] = mapped_column(Float)
    net_tx_avg: Mapped[float | None] = mapped_column(Float)
    # samples per service in which it was down, e.g. {"redis": 2}
    service_down: Mapped[dict] = mapped_column(JSON, default=dict)


class ServerMonthlyUsage(Base):
    """Utilisation per server per calendar month (Phase 12), computed from hourly rollups before they are
    purged, so trends cover months or years whatever the rollup retention. Small: one row per server-month."""

    __tablename__ = "server_monthly_usage"
    __table_args__ = (UniqueConstraint("server_id", "month", name="uq_server_monthly_usage_server_month"),)

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    server_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("servers.id", ondelete="CASCADE"), index=True)
    month: Mapped[datetime] = mapped_column(DateTime(timezone=True))   # first instant of the month, UTC
    hours: Mapped[int] = mapped_column(Integer)                         # hours with at least one sample
    hours_in_period: Mapped[int] = mapped_column(Integer)               # hours in the month so far (to "now" for the current month)
    cpu_avg: Mapped[float | None] = mapped_column(Float)
    cpu_p95: Mapped[float | None] = mapped_column(Float)                # p95 of hourly averages
    cpu_max: Mapped[float | None] = mapped_column(Float)
    mem_avg: Mapped[float | None] = mapped_column(Float)
    mem_p95: Mapped[float | None] = mapped_column(Float)
    disk_max: Mapped[float | None] = mapped_column(Float)
    disk_last: Mapped[float | None] = mapped_column(Float)
    net_avg_kbps: Mapped[float | None] = mapped_column(Float)
    service_down: Mapped[dict] = mapped_column(JSON, default=dict)      # samples per service in which it was down
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
