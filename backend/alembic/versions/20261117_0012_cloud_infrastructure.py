"""cloud accounts, infrastructure stacks and Terraform runs (Phase 13)

Revision ID: 0012
Revises: 0011
Create Date: 2026-11-17

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _ts() -> list[sa.Column]:
    return [sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False)]


def upgrade() -> None:
    op.create_table(
        "cloud_accounts",
        sa.Column("client_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("default_region", sa.String(length=64), nullable=False),
        sa.Column("auth", sa.JSON(), nullable=False),
        sa.Column("state", sa.JSON(), nullable=False),
        sa.Column("created_by_id", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        *_ts(),
        sa.ForeignKeyConstraint(["client_id"], ["clients.id"], name=op.f("fk_cloud_accounts_client_id_clients"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], name=op.f("fk_cloud_accounts_created_by_id_users"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cloud_accounts")),
        sa.UniqueConstraint("client_id", "name", name="uq_cloud_accounts_client_name"),
    )
    op.create_index(op.f("ix_cloud_accounts_client_id"), "cloud_accounts", ["client_id"], unique=False)

    op.create_table(
        "infra_stacks",
        sa.Column("client_id", sa.Uuid(), nullable=False),
        sa.Column("cloud_account_id", sa.Uuid(), nullable=False),
        sa.Column("deployment_id", sa.Uuid(), nullable=True),
        sa.Column("name", sa.String(length=32), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("region", sa.String(length=64), nullable=False),
        sa.Column("tier", sa.Integer(), nullable=False),
        sa.Column("environment", sa.String(length=16), nullable=False),
        sa.Column("spec", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("state_key", sa.String(length=255), nullable=False),
        sa.Column("outputs", sa.JSON(), nullable=False),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by_id", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        *_ts(),
        sa.ForeignKeyConstraint(["client_id"], ["clients.id"], name=op.f("fk_infra_stacks_client_id_clients"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["cloud_account_id"], ["cloud_accounts.id"], name=op.f("fk_infra_stacks_cloud_account_id_cloud_accounts"), ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["deployment_id"], ["deployments.id"], name=op.f("fk_infra_stacks_deployment_id_deployments"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], name=op.f("fk_infra_stacks_created_by_id_users"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_infra_stacks")),
        sa.UniqueConstraint("client_id", "name", name="uq_infra_stacks_client_name"),
        sa.UniqueConstraint("deployment_id", name=op.f("uq_infra_stacks_deployment_id")),
    )
    op.create_index(op.f("ix_infra_stacks_client_id"), "infra_stacks", ["client_id"], unique=False)
    op.create_index(op.f("ix_infra_stacks_cloud_account_id"), "infra_stacks", ["cloud_account_id"], unique=False)

    op.create_table(
        "infra_runs",
        sa.Column("stack_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("phase", sa.String(length=32), nullable=True),
        sa.Column("requested_by_id", sa.Uuid(), nullable=True),
        sa.Column("approved_by_id", sa.Uuid(), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("plan_run_id", sa.Uuid(), nullable=True),
        sa.Column("spec_hash", sa.String(length=64), nullable=True),
        sa.Column("plan_blob", sa.Text(), nullable=True),
        sa.Column("changes", sa.JSON(), nullable=False),
        sa.Column("log", sa.Text(), nullable=False),
        sa.Column("error_summary", sa.Text(), nullable=True),
        sa.Column("celery_task_id", sa.String(length=255), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        *_ts(),
        sa.ForeignKeyConstraint(["stack_id"], ["infra_stacks.id"], name=op.f("fk_infra_runs_stack_id_infra_stacks"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["requested_by_id"], ["users.id"], name=op.f("fk_infra_runs_requested_by_id_users"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["approved_by_id"], ["users.id"], name=op.f("fk_infra_runs_approved_by_id_users"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["plan_run_id"], ["infra_runs.id"], name=op.f("fk_infra_runs_plan_run_id_infra_runs"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_infra_runs")),
    )
    op.create_index(op.f("ix_infra_runs_stack_id"), "infra_runs", ["stack_id"], unique=False)
    op.create_index(op.f("ix_infra_runs_status"), "infra_runs", ["status"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_infra_runs_status"), table_name="infra_runs")
    op.drop_index(op.f("ix_infra_runs_stack_id"), table_name="infra_runs")
    op.drop_table("infra_runs")
    op.drop_index(op.f("ix_infra_stacks_cloud_account_id"), table_name="infra_stacks")
    op.drop_index(op.f("ix_infra_stacks_client_id"), table_name="infra_stacks")
    op.drop_table("infra_stacks")
    op.drop_index(op.f("ix_cloud_accounts_client_id"), table_name="cloud_accounts")
    op.drop_table("cloud_accounts")
