"""monthly utilisation per server (Phase 12)

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-19

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "server_monthly_usage",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), autoincrement=True, nullable=False),
        sa.Column("server_id", sa.Uuid(), nullable=False),
        sa.Column("month", sa.DateTime(timezone=True), nullable=False),
        sa.Column("hours", sa.Integer(), nullable=False),
        sa.Column("hours_in_period", sa.Integer(), nullable=False),
        sa.Column("cpu_avg", sa.Float(), nullable=True),
        sa.Column("cpu_p95", sa.Float(), nullable=True),
        sa.Column("cpu_max", sa.Float(), nullable=True),
        sa.Column("mem_avg", sa.Float(), nullable=True),
        sa.Column("mem_p95", sa.Float(), nullable=True),
        sa.Column("disk_max", sa.Float(), nullable=True),
        sa.Column("disk_last", sa.Float(), nullable=True),
        sa.Column("net_avg_kbps", sa.Float(), nullable=True),
        sa.Column("service_down", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["server_id"], ["servers.id"], name=op.f("fk_server_monthly_usage_server_id_servers"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_server_monthly_usage")),
        sa.UniqueConstraint("server_id", "month", name="uq_server_monthly_usage_server_month"),
    )
    op.create_index(op.f("ix_server_monthly_usage_server_id"), "server_monthly_usage", ["server_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_server_monthly_usage_server_id"), table_name="server_monthly_usage")
    op.drop_table("server_monthly_usage")
