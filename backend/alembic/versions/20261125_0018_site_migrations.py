"""site migrations onto Launchpad (Phase 15)

Revision ID: 0018
Revises: 0017
Create Date: 2026-11-25

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_KINDS = ("preflight", "plan", "execute", "verify", "usage", "restore_test", "security_scan",
             "harden_plan", "harden", "patch_plan", "patch", "app_deploy", "app_action")
NEW_KINDS = (*OLD_KINDS, "migration_check", "migration", "migration_rollback")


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
    op.create_table(
        "site_migrations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("client_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("target_deployment_id", sa.Uuid(), nullable=False),
        sa.Column("target_site", sa.String(length=255), nullable=False),
        sa.Column("source_kind", sa.String(length=16), nullable=False),
        sa.Column("source_deployment_id", sa.Uuid(), nullable=True),
        sa.Column("source_site", sa.String(length=255), nullable=True),
        sa.Column("transfer", sa.String(length=16), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("purpose", sa.String(length=16), server_default="migration", nullable=False),
        sa.Column("status", sa.String(length=32), server_default="draft", nullable=False),
        sa.Column("check_result", sa.JSON(), nullable=True),
        sa.Column("cutover", sa.JSON(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_by_id", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(["client_id"], ["clients.id"], name=op.f("fk_site_migrations_client_id_clients"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["target_deployment_id"], ["deployments.id"],
                                name=op.f("fk_site_migrations_target_deployment_id_deployments"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["source_deployment_id"], ["deployments.id"],
                                name=op.f("fk_site_migrations_source_deployment_id_deployments"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], name=op.f("fk_site_migrations_created_by_id_users"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_site_migrations")),
    )
    for col in ("client_id", "target_deployment_id", "source_deployment_id", "status"):
        op.create_index(op.f(f"ix_site_migrations_{col}"), "site_migrations", [col], unique=False)


def downgrade() -> None:
    op.drop_table("site_migrations")
    op.execute(f"DELETE FROM runs WHERE kind IN ({', '.join(repr(k) for k in NEW_KINDS if k not in OLD_KINDS)})")
    _set_kinds(OLD_KINDS, NEW_KINDS)
