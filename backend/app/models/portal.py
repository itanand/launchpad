"""Client portal (Phase 21, docs/decisions.md D33): launch policies, the client's requests, site uptime."""

import uuid
from datetime import date, datetime

from sqlalchemy import JSON, Boolean, Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, Timestamps, UUIDPk, utcnow


class LaunchPolicy(UUIDPk, Timestamps, Base):
    """What a client's own admins may do on one bench without an engineer.

    Saving it is a recorded approval (approved_by / approved_at, revision + 1): launches, app additions and site
    deletions that fit it run under that approval. Anything outside it is refused with a clear message."""

    __tablename__ = "launch_policies"

    deployment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("deployments.id", ondelete="CASCADE"), unique=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    label: Mapped[str] = mapped_column(String(100))                 # what the client sees instead of hostnames/IPs
    allowed_apps: Mapped[list] = mapped_column(JSON, default=list)  # app names already on the bench
    max_sites: Mapped[int] = mapped_column(Integer, default=5)      # sites added to the bench (the first site not counted)
    min_free_disk_gb: Mapped[int] = mapped_column(Integer, default=10)
    parent_domains: Mapped[list] = mapped_column(JSON, default=list)  # subdomains go under these
    allow_custom_domains: Mapped[bool] = mapped_column(Boolean, default=False)
    allow_app_install: Mapped[bool] = mapped_column(Boolean, default=True)
    allow_site_delete: Mapped[bool] = mapped_column(Boolean, default=True)
    # Production: run at once (True) or wait for the client's maintenance window (False). Admins only.
    run_anytime: Mapped[bool] = mapped_column(Boolean, default=False)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    approved_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    dns_check: Mapped[dict] = mapped_column(JSON, default=dict)     # {domain: {ok, resolved, expected, checked_at}}

    deployment: Mapped["Deployment"] = relationship()  # noqa: F821


class PortalRequest(UUIDPk, Timestamps, Base):
    """One thing a client user asked for in the portal: launch a site, add an app, delete a site, back up now.

    Runs as a day-2 plan, then (if the plan is clean and the request fits the policy) a day-2 change approved by the
    launch policy. `status` and `stage` are what the client sees; engineers see the runs."""

    __tablename__ = "portal_requests"

    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), index=True)
    deployment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("deployments.id", ondelete="CASCADE"), index=True)
    policy_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("launch_policies.id", ondelete="SET NULL"))
    policy_revision: Mapped[int | None] = mapped_column(Integer)
    op: Mapped[str] = mapped_column(String(24))                     # site_add | app_install | site_delete | backup
    site_name: Mapped[str] = mapped_column(String(255), index=True)
    params: Mapped[dict] = mapped_column(JSON, default=dict)        # apps, app, first user (name, email), setup defaults
    # queued | planning | waiting_window | running | succeeded | failed | refused
    status: Mapped[str] = mapped_column(String(24), default="queued", index=True)
    message: Mapped[str | None] = mapped_column(Text)                # client-facing, plain language
    plan_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("runs.id", ondelete="SET NULL"))
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("runs.id", ondelete="SET NULL"))
    requested_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    retried_from_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("portal_requests.id", ondelete="SET NULL"))
    retried_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Launches: whether the set-password email reached the first user ({sent, detail, at}).
    email: Mapped[dict] = mapped_column(JSON, default=dict)
    # A failed request stays "open" (an incident) until an engineer retries it successfully or closes it.
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SiteUptime(UUIDPk, Base):
    """Launchpad's own HTTPS check of a site (/api/method/ping), every 5 minutes, counted per day."""

    __tablename__ = "site_uptime"
    __table_args__ = (UniqueConstraint("deployment_id", "site_name", "day", name="uq_site_uptime_dep_site_day"),)

    deployment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("deployments.id", ondelete="CASCADE"), index=True)
    site_name: Mapped[str] = mapped_column(String(255))
    day: Mapped[date] = mapped_column(Date)
    checks: Mapped[int] = mapped_column(Integer, default=0)
    ok: Mapped[int] = mapped_column(Integer, default=0)
    last_ok: Mapped[bool | None] = mapped_column(Boolean)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
