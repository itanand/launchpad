"""day-2 operations: run kinds, second bench, extra sites, maintenance windows (Phase 16)

Revision ID: 0019
Revises: 0018
Create Date: 2026-11-25

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_KINDS = ("preflight", "plan", "execute", "verify", "usage", "restore_test", "security_scan",
             "harden_plan", "harden", "patch_plan", "patch", "app_deploy", "app_action",
             "migration_check", "migration", "migration_rollback")
NEW_KINDS = (*OLD_KINDS, "day2_plan", "day2")


def _kind(values):
    return sa.Enum(*values, name="run_kind", native_enum=False, create_constraint=True, length=32)


def _set_kinds(new, old) -> None:
    if op.get_bind().dialect.name == "sqlite":
        with op.batch_alter_table("runs", recreate="always") as b:
            b.alter_column("kind", existing_type=_kind(old), type_=_kind(new), existing_nullable=False)
    else:
        op.drop_constraint(op.f("ck_runs_run_kind"), "runs", type_="check")
        allowed = ", ".join(f"'{v}'" for v in new)
        op.create_check_constraint(op.f("ck_runs_run_kind"), "runs", f"kind IN ({allowed})")


def upgrade() -> None:
    _set_kinds(NEW_KINDS, OLD_KINDS)
    with op.batch_alter_table("deployments") as b:
        b.add_column(sa.Column("host_deployment_id", sa.Uuid(), nullable=True))
        b.add_column(sa.Column("extra_sites", sa.JSON(), server_default="[]", nullable=False))
        b.create_foreign_key(op.f("fk_deployments_host_deployment_id_deployments"), "deployments", ["host_deployment_id"], ["id"],
                             ondelete="SET NULL")
        b.create_index(op.f("ix_deployments_host_deployment_id"), ["host_deployment_id"], unique=False)
    with op.batch_alter_table("clients") as b:
        b.add_column(sa.Column("maintenance_windows", sa.JSON(), server_default="[]", nullable=False))
        b.add_column(sa.Column("timezone", sa.String(length=64), server_default="UTC", nullable=False))


def downgrade() -> None:
    with op.batch_alter_table("clients") as b:
        b.drop_column("timezone")
        b.drop_column("maintenance_windows")
    with op.batch_alter_table("deployments") as b:
        b.drop_index(op.f("ix_deployments_host_deployment_id"))
        b.drop_constraint(op.f("fk_deployments_host_deployment_id_deployments"), type_="foreignkey")
        b.drop_column("extra_sites")
        b.drop_column("host_deployment_id")
    op.execute("DELETE FROM runs WHERE kind IN ('day2_plan', 'day2')")
    _set_kinds(OLD_KINDS, NEW_KINDS)
