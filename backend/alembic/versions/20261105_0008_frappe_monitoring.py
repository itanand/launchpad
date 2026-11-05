"""frappe benches, sites, samples and version events (Phase 10 Frappe-specific monitoring)

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-05

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BIGID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def _ts():
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "frappe_benches",
        sa.Column("server_id", sa.Uuid(), nullable=False),
        sa.Column("deployment_id", sa.Uuid(), nullable=False),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("probe_version", sa.String(length=32), nullable=True),
        sa.Column("queues", sa.JSON(), nullable=False),
        sa.Column("workers", sa.JSON(), nullable=False),
        sa.Column("failed_jobs", sa.JSON(), nullable=False),
        sa.Column("long_running", sa.JSON(), nullable=False),
        sa.Column("errors", sa.JSON(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        *_ts(),
        sa.ForeignKeyConstraint(["server_id"], ["servers.id"], name=op.f("fk_frappe_benches_server_id_servers"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["deployment_id"], ["deployments.id"], name=op.f("fk_frappe_benches_deployment_id_deployments"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_frappe_benches")),
        sa.UniqueConstraint("server_id", name=op.f("uq_frappe_benches_server_id")),
    )
    with op.batch_alter_table("frappe_benches") as b:
        b.create_index(b.f("ix_frappe_benches_deployment_id"), ["deployment_id"], unique=False)

    op.create_table(
        "frappe_sites",
        sa.Column("deployment_id", sa.Uuid(), nullable=False),
        sa.Column("server_id", sa.Uuid(), nullable=True),
        sa.Column("site_name", sa.String(length=255), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("apps", sa.JSON(), nullable=False),
        sa.Column("frappe_version", sa.String(length=64), nullable=True),
        sa.Column("erpnext_version", sa.String(length=64), nullable=True),
        sa.Column("scheduler", sa.JSON(), nullable=False),
        sa.Column("error_log", sa.JSON(), nullable=False),
        sa.Column("scheduled_job_failures", sa.JSON(), nullable=False),
        sa.Column("errors", sa.JSON(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        *_ts(),
        sa.ForeignKeyConstraint(["deployment_id"], ["deployments.id"], name=op.f("fk_frappe_sites_deployment_id_deployments"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["server_id"], ["servers.id"], name=op.f("fk_frappe_sites_server_id_servers"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_frappe_sites")),
        sa.UniqueConstraint("deployment_id", "site_name", name="uq_frappe_sites_deployment_site"),
    )
    with op.batch_alter_table("frappe_sites") as b:
        b.create_index(b.f("ix_frappe_sites_deployment_id"), ["deployment_id"], unique=False)

    op.create_table(
        "frappe_samples",
        sa.Column("id", BIGID, autoincrement=True, nullable=False),
        sa.Column("server_id", sa.Uuid(), nullable=False),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("queued", sa.Integer(), nullable=False),
        sa.Column("running", sa.Integer(), nullable=False),
        sa.Column("failed", sa.Integer(), nullable=False),
        sa.Column("workers", sa.Integer(), nullable=False),
        sa.Column("busy_workers", sa.Integer(), nullable=False),
        sa.Column("long_running", sa.Integer(), nullable=False),
        sa.Column("errors_last_hour", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["server_id"], ["servers.id"], name=op.f("fk_frappe_samples_server_id_servers"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_frappe_samples")),
    )
    op.create_index("ix_frappe_samples_server_collected", "frappe_samples", ["server_id", "collected_at"], unique=False)

    op.create_table(
        "frappe_version_events",
        sa.Column("site_id", sa.Uuid(), nullable=False),
        sa.Column("app", sa.String(length=64), nullable=False),
        sa.Column("old_version", sa.String(length=64), nullable=True),
        sa.Column("new_version", sa.String(length=64), nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["site_id"], ["frappe_sites.id"], name=op.f("fk_frappe_version_events_site_id_frappe_sites"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_frappe_version_events")),
    )
    with op.batch_alter_table("frappe_version_events") as b:
        b.create_index(b.f("ix_frappe_version_events_site_id"), ["site_id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("frappe_version_events") as b:
        b.drop_index(b.f("ix_frappe_version_events_site_id"))
    op.drop_table("frappe_version_events")
    op.drop_index("ix_frappe_samples_server_collected", table_name="frappe_samples")
    op.drop_table("frappe_samples")
    with op.batch_alter_table("frappe_sites") as b:
        b.drop_index(b.f("ix_frappe_sites_deployment_id"))
    op.drop_table("frappe_sites")
    with op.batch_alter_table("frappe_benches") as b:
        b.drop_index(b.f("ix_frappe_benches_deployment_id"))
    op.drop_table("frappe_benches")
