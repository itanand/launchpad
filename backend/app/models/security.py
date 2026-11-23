"""Continuous security monitoring (Phase 19D)."""

import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Integer, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, Timestamps, UUIDPk


class ServerSecurityState(UUIDPk, Timestamps, Base):
    """The latest security facts the agent reported for one server (hourly), and what the rules made of them."""

    __tablename__ = "server_security_states"

    server_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("servers.id", ondelete="CASCADE"), unique=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    facts: Mapped[dict] = mapped_column(JSON, default=dict)
    checks: Mapped[list] = mapped_column(JSON, default=list)
    score: Mapped[int | None] = mapped_column(Integer)
    security_updates: Mapped[int] = mapped_column(Integer, default=0)
    # When pending security updates were first seen (cleared once none are pending): drives the alert.
    security_updates_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failed_logins_1h: Mapped[int | None] = mapped_column(Integer)
    reboot_required: Mapped[bool] = mapped_column(default=False)

    server: Mapped["Server"] = relationship()  # noqa: F821


class SiteCertificate(UUIDPk, Timestamps, Base):
    """Daily certificate check of a deployment's site, from Launchpad."""

    __tablename__ = "site_certificates"

    deployment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("deployments.id", ondelete="CASCADE"), unique=True)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    days_left: Mapped[float | None] = mapped_column(Float)
    error: Mapped[str | None] = mapped_column(Text)
