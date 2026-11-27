"""App hosting, Vercel-style (Phase 18). See docs/decisions.md D26.

A hosting environment is a Deployment with kind "hosting" (its servers have the role `hosting`). Apps live on one
of its servers; each deploy is a HostingRelease built into an image on that server. Environment variable values,
webhook secrets and add-on passwords are encrypted Secrets, never columns here.
"""

import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, Uuid, false, true
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, Timestamps, UUIDPk


class HostingApp(UUIDPk, Timestamps, Base):
    __tablename__ = "hosting_apps"

    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), index=True)
    deployment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("deployments.id", ondelete="CASCADE"), index=True)
    server_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("servers.id", ondelete="CASCADE"), index=True)
    # Previews (18D): a copy of the parent app for one pull request or branch.
    parent_app_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("hosting_apps.id", ondelete="CASCADE"), index=True)
    preview_key: Mapped[str | None] = mapped_column(String(64))  # pr-12 | br-feature-x
    name: Mapped[str] = mapped_column(String(64))  # slug, unique per server among apps not removed
    repo_url: Mapped[str] = mapped_column(String(512))
    branch: Mapped[str] = mapped_column(String(255))
    platform: Mapped[str] = mapped_column(String(16))  # static | react | nextjs | node | python | dockerfile
    root_dir: Mapped[str] = mapped_column(String(255), default="")
    install_command: Mapped[str | None] = mapped_column(String(500))
    build_command: Mapped[str | None] = mapped_column(String(500))
    start_command: Mapped[str | None] = mapped_column(String(500))
    output_dir: Mapped[str | None] = mapped_column(String(255))
    runtime_version: Mapped[str | None] = mapped_column(String(16))  # Node or Python version; None = preset default
    container_port: Mapped[int] = mapped_column(Integer)
    # Blue/green: the app uses host_port and host_port + 1 on 127.0.0.1; Caddy points at the live one.
    host_port: Mapped[int] = mapped_column(Integer)
    active_slot: Mapped[int | None] = mapped_column(Integer)  # 0 | 1 | None (never deployed)
    domains: Mapped[list] = mapped_column(JSON, default=list)
    cpu_limit: Mapped[float] = mapped_column(Float, default=1.0)
    memory_mb: Mapped[int] = mapped_column(Integer, default=512)
    health_path: Mapped[str] = mapped_column(String(255), default="/")
    # [{"key": "API_URL", "build_time": false}, ...]: names and flags only; values are in an encrypted Secret.
    env_meta: Mapped[list] = mapped_column(JSON, default=list)
    # new | deploying | live | failed | stopped | removed
    status: Mapped[str] = mapped_column(String(16), default="new", index=True)
    current_release_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    auto_deploy: Mapped[bool] = mapped_column(Boolean, default=False)
    previews_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    preview_domain: Mapped[str | None] = mapped_column(String(255))  # wildcard base, e.g. preview.acme.com
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # Phase 20D: code checks before every build (never blocking), and a passive DAST scan after non-production deploys.
    code_checks: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    dast_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())

    deployment: Mapped["Deployment"] = relationship()  # noqa: F821
    server: Mapped["Server"] = relationship()  # noqa: F821
    releases: Mapped[list["HostingRelease"]] = relationship(
        back_populates="app", cascade="all, delete-orphan", foreign_keys="HostingRelease.app_id",
        order_by="HostingRelease.created_at.desc()",
    )
    addons: Mapped[list["HostingAddon"]] = relationship(back_populates="app", cascade="all, delete-orphan")


class HostingRelease(UUIDPk, Timestamps, Base):
    """One deploy or rollback of an app: the image built on the server, and what it was built from."""

    __tablename__ = "hosting_releases"

    app_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("hosting_apps.id", ondelete="CASCADE"), index=True)
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("runs.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(16), default="deploy")  # deploy | rollback
    branch: Mapped[str] = mapped_column(String(255))
    commit_sha: Mapped[str | None] = mapped_column(String(64))
    image_tag: Mapped[str] = mapped_column(String(64))  # lp/<app>:<image_tag>
    rollback_of_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)  # the release whose image is reused
    # queued | awaiting_approval | building | live | failed | superseded | cancelled
    status: Mapped[str] = mapped_column(String(24), default="queued", index=True)
    trigger: Mapped[str] = mapped_column(String(16), default="user")  # user | webhook
    requested_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    live_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)

    app: Mapped[HostingApp] = relationship(back_populates="releases", foreign_keys=[app_id])


class HostingAddon(UUIDPk, Timestamps, Base):
    """A PostgreSQL or Redis container for one app (18D), on the app's private Docker network, with a volume."""

    __tablename__ = "hosting_addons"

    app_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("hosting_apps.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # postgres | redis
    status: Mapped[str] = mapped_column(String(16), default="new")  # new | running | failed

    app: Mapped[HostingApp] = relationship(back_populates="addons")


class HostingAppState(UUIDPk, Timestamps, Base):
    """Latest health and resource use of an app, from the hosting server's 5-minute facts (18D)."""

    __tablename__ = "hosting_app_states"

    app_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("hosting_apps.id", ondelete="CASCADE"), unique=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    running: Mapped[bool] = mapped_column(Boolean, default=False)
    healthy: Mapped[bool | None] = mapped_column(Boolean)
    http_status: Mapped[int | None] = mapped_column(Integer)
    cpu_pct: Mapped[float | None] = mapped_column(Float)
    mem_mb: Mapped[float | None] = mapped_column(Float)
    restarts: Mapped[int | None] = mapped_column(Integer)
    detail: Mapped[str | None] = mapped_column(Text)
