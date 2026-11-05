"""monitoring agents, metric samples and hourly rollups (Phase 10)

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-05

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BIGID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "monitoring_agents",
        sa.Column("server_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("token_prefix", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_collection_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("last_ip", sa.String(length=64), nullable=True),
        sa.Column("agent_version", sa.String(length=32), nullable=True),
        sa.Column("reported_hostname", sa.String(length=255), nullable=True),
        sa.Column("created_by_id", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["server_id"], ["servers.id"], name=op.f("fk_monitoring_agents_server_id_servers"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], name=op.f("fk_monitoring_agents_created_by_id_users"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_monitoring_agents")),
        sa.UniqueConstraint("server_id", name=op.f("uq_monitoring_agents_server_id")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_monitoring_agents_token_hash")),
    )
    op.create_table(
        "metric_samples",
        sa.Column("id", BIGID, autoincrement=True, nullable=False),
        sa.Column("server_id", sa.Uuid(), nullable=False),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cpu_pct", sa.Float(), nullable=True),
        sa.Column("load1", sa.Float(), nullable=True),
        sa.Column("mem_used_pct", sa.Float(), nullable=True),
        sa.Column("mem_total_mb", sa.Float(), nullable=True),
        sa.Column("swap_used_pct", sa.Float(), nullable=True),
        sa.Column("disk_used_pct", sa.Float(), nullable=True),
        sa.Column("disk_total_gb", sa.Float(), nullable=True),
        sa.Column("net_rx_bps", sa.Float(), nullable=True),
        sa.Column("net_tx_bps", sa.Float(), nullable=True),
        sa.Column("services", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["server_id"], ["servers.id"], name=op.f("fk_metric_samples_server_id_servers"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_metric_samples")),
    )
    op.create_index("ix_metric_samples_server_collected", "metric_samples", ["server_id", "collected_at"], unique=False)
    op.create_table(
        "metric_rollups",
        sa.Column("id", BIGID, autoincrement=True, nullable=False),
        sa.Column("server_id", sa.Uuid(), nullable=False),
        sa.Column("hour", sa.DateTime(timezone=True), nullable=False),
        sa.Column("samples", sa.Integer(), nullable=False),
        sa.Column("cpu_avg", sa.Float(), nullable=True),
        sa.Column("cpu_max", sa.Float(), nullable=True),
        sa.Column("mem_avg", sa.Float(), nullable=True),
        sa.Column("mem_max", sa.Float(), nullable=True),
        sa.Column("disk_max", sa.Float(), nullable=True),
        sa.Column("net_rx_avg", sa.Float(), nullable=True),
        sa.Column("net_tx_avg", sa.Float(), nullable=True),
        sa.Column("service_down", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["server_id"], ["servers.id"], name=op.f("fk_metric_rollups_server_id_servers"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_metric_rollups")),
        sa.UniqueConstraint("server_id", "hour", name="uq_metric_rollups_server_hour"),
    )
    with op.batch_alter_table("metric_rollups") as batch_op:
        batch_op.create_index(batch_op.f("ix_metric_rollups_server_id"), ["server_id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("metric_rollups") as batch_op:
        batch_op.drop_index(batch_op.f("ix_metric_rollups_server_id"))
    op.drop_table("metric_rollups")
    op.drop_index("ix_metric_samples_server_collected", table_name="metric_samples")
    op.drop_table("metric_samples")
    op.drop_table("monitoring_agents")
