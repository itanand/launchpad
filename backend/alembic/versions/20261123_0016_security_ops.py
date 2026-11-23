"""hardening and patch runs, run params, security states (Phase 19B-D)

Revision ID: 0016
Revises: 0015
Create Date: 2026-11-23

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_KINDS = ("preflight", "plan", "execute", "verify", "usage", "restore_test", "security_scan")
NEW_KINDS = (*OLD_KINDS, "harden_plan", "harden", "patch_plan", "patch")


def _kind(values):
    return sa.Enum(*values, name="run_kind", native_enum=False, create_constraint=True, length=32)


def _set_kinds(values, add_params: bool | None = None) -> None:
    if op.get_bind().dialect.name == "sqlite":
        with op.batch_alter_table("runs", recreate="always") as batch_op:
            batch_op.alter_column("kind", existing_type=_kind(OLD_KINDS if values == NEW_KINDS else NEW_KINDS),
                                  type_=_kind(values), existing_nullable=False)
            if add_params is True:
                batch_op.add_column(sa.Column("params", sa.JSON(), nullable=True))
            elif add_params is False:
                batch_op.drop_column("params")
    else:
        op.drop_constraint(op.f("ck_runs_run_kind"), "runs", type_="check")
        allowed = ", ".join(f"'{v}'" for v in values)
        op.create_check_constraint(op.f("ck_runs_run_kind"), "runs", f"kind IN ({allowed})")
        if add_params is True:
            op.add_column("runs", sa.Column("params", sa.JSON(), nullable=True))
        elif add_params is False:
            op.drop_column("runs", "params")


def upgrade() -> None:
    _set_kinds(NEW_KINDS, add_params=True)
    op.create_table(
        "server_security_states",
        sa.Column("server_id", sa.Uuid(), nullable=False),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("facts", sa.JSON(), nullable=False),
        sa.Column("checks", sa.JSON(), nullable=False),
        sa.Column("score", sa.Integer(), nullable=True),
        sa.Column("security_updates", sa.Integer(), nullable=False),
        sa.Column("security_updates_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failed_logins_1h", sa.Integer(), nullable=True),
        sa.Column("reboot_required", sa.Boolean(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["server_id"], ["servers.id"], name=op.f("fk_server_security_states_server_id_servers"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_server_security_states")),
        sa.UniqueConstraint("server_id", name=op.f("uq_server_security_states_server_id")),
    )
    op.create_table(
        "site_certificates",
        sa.Column("deployment_id", sa.Uuid(), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("days_left", sa.Float(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["deployment_id"], ["deployments.id"], name=op.f("fk_site_certificates_deployment_id_deployments"),
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_site_certificates")),
        sa.UniqueConstraint("deployment_id", name=op.f("uq_site_certificates_deployment_id")),
    )


def downgrade() -> None:
    op.drop_table("site_certificates")
    op.drop_table("server_security_states")
    op.execute("DELETE FROM runs WHERE kind IN ('harden_plan', 'harden', 'patch_plan', 'patch')")
    _set_kinds(OLD_KINDS, add_params=False)
