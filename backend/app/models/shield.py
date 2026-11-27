"""Shield (Phase 20): exposure scans, code checks, suppressions and score history. See docs/decisions.md D30, D32.

Every table here belongs to a client (client_id), so per-client access (Phase 17, app/core/scope.py) applies.
"""

import uuid
from datetime import date, datetime

from sqlalchemy import JSON, Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPk, utcnow


class ScanTarget(UUIDPk, Timestamps, Base):
    """An address an admin added to a client's scan scope, with the recorded authorisation (20B scope guard).

    A client's registered servers are always in scope; anything else must be listed here first."""

    __tablename__ = "shield_scan_targets"
    __table_args__ = (UniqueConstraint("client_id", "address", name="uq_shield_scan_targets_client_address"),)

    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), index=True)
    address: Mapped[str] = mapped_column(String(255))  # public IP or hostname
    label: Mapped[str | None] = mapped_column(String(255))
    # Ports that are meant to be open (e.g. [22, 80, 443]); anything else is a finding.
    expected_ports: Mapped[list] = mapped_column(JSON, default=list)
    # Who authorised scanning it, and the reference (ticket, contract clause, email).
    authorised_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    authorised_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    reference: Mapped[str] = mapped_column(String(500))


class ExposureScan(UUIDPk, Timestamps, Base):
    """One external port scan (nmap from the Launchpad worker) of one public IP."""

    __tablename__ = "shield_exposure_scans"

    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), index=True)
    server_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("servers.id", ondelete="SET NULL"), index=True)
    target_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("shield_scan_targets.id", ondelete="SET NULL"))
    address: Mapped[str] = mapped_column(String(255))  # what was asked for
    ip: Mapped[str] = mapped_column(String(64), index=True)  # what was scanned
    profile: Mapped[str] = mapped_column(String(16), default="top1000")  # top100 | top1000 | full
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)  # queued | running | succeeded | failed
    trigger: Mapped[str] = mapped_column(String(16), default="user")  # user | schedule
    requested_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # [{port, protocol, state, service, product, version, tls: {...}}]
    ports: Mapped[list] = mapped_column(JSON, default=list)
    # [{id, severity, title, detail, fix, port, fix_tags, deployment_id}]
    findings: Mapped[list] = mapped_column(JSON, default=list)
    # Against the previous finished scan of the same IP: {opened: [port], closed: [port], previous_scan_id}
    changes: Mapped[dict] = mapped_column(JSON, default=dict)
    summary: Mapped[dict] = mapped_column(JSON, default=dict)
    scanner: Mapped[str | None] = mapped_column(String(64))  # e.g. "nmap 7.93"
    error: Mapped[str | None] = mapped_column(Text)


class ScanSchedule(UUIDPk, Timestamps, Base):
    """Scheduled exposure scans for a client: frequency chosen by the user (D30)."""

    __tablename__ = "shield_scan_schedules"

    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), unique=True)
    frequency: Mapped[str] = mapped_column(String(16), default="off")  # off | daily | weekly | monthly
    profile: Mapped[str] = mapped_column(String(16), default="top1000")
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class CodeCheck(UUIDPk, Base):
    """The result of one set of code checks (20D): a hosted app's code or image, a custom Frappe app, generated
    Terraform, or a passive DAST scan. Findings never hold a secret's value (file and line only)."""

    __tablename__ = "shield_code_checks"

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), index=True)
    # code | image | frappe_app | iac | dast
    kind: Mapped[str] = mapped_column(String(16), index=True)
    app_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("hosting_apps.id", ondelete="CASCADE"), index=True)
    release_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("hosting_releases.id", ondelete="SET NULL"))
    deployment_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("deployments.id", ondelete="CASCADE"), index=True)
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("runs.id", ondelete="SET NULL"))
    infra_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("infra_runs.id", ondelete="SET NULL"))
    # What was checked, for people: "acme-web @ main", "custom_app (https://github.com/x/y @ develop)".
    subject: Mapped[str] = mapped_column(String(500))
    # A stable key per thing checked, so "latest check" and history work: app:<id>:code, frappe:<dep>:<repo>, ...
    subject_key: Mapped[str] = mapped_column(String(255), index=True)
    commit_sha: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="done")  # running | done | error
    # [{fingerprint, tool, category, rule, severity, title, file, line, package, installed, fixed, fix}]
    findings: Mapped[list] = mapped_column(JSON, default=list)
    tools: Mapped[dict] = mapped_column(JSON, default=dict)  # tool -> version or "error: ..."
    # Image checks: the SBOM's components [{name, version, type, purl}] (CycloneDX download is built from this).
    sbom: Mapped[list | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(Text)


class FindingSuppression(UUIDPk, Base):
    """A finding someone accepted, with the reason and an expiry (20D). Matches by fingerprint, per client (and app)."""

    __tablename__ = "shield_suppressions"

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), index=True)
    subject_key: Mapped[str | None] = mapped_column(String(255))  # None = every subject of the client
    fingerprint: Mapped[str] = mapped_column(String(64), index=True)
    title: Mapped[str] = mapped_column(String(500))
    reason: Mapped[str] = mapped_column(String(1000))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class ShieldScore(UUIDPk, Base):
    """A client's Shield score for one day (written daily), for the trend chart."""

    __tablename__ = "shield_scores"
    __table_args__ = (UniqueConstraint("client_id", "day", name="uq_shield_scores_client_day"),)

    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), index=True)
    day: Mapped[date] = mapped_column(Date)
    score: Mapped[int | None] = mapped_column(Integer)
    parts: Mapped[dict] = mapped_column(JSON, default=dict)  # servers / exposure / code scores and counts
