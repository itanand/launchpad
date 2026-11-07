"""backup history per site + restore_test run kind (Phase 10 backup intelligence)

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-07

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_KINDS = ("preflight", "plan", "execute", "verify", "usage")
NEW_KINDS = (*OLD_KINDS, "restore_test")


def _kind(values):
    return sa.Enum(*values, name="run_kind", native_enum=False, create_constraint=True, length=32)


def _set_kinds(values) -> None:
    if op.get_bind().dialect.name == "sqlite":
        # SQLite: batch mode recreates the table with the new CHECK constraint.
        with op.batch_alter_table("runs", recreate="always") as batch_op:
            batch_op.alter_column("kind", existing_type=_kind(OLD_KINDS if values == NEW_KINDS else NEW_KINDS),
                                  type_=_kind(values), existing_nullable=False)
    else:
        op.drop_constraint(op.f("ck_runs_run_kind"), "runs", type_="check")
        allowed = ", ".join(f"'{v}'" for v in values)
        op.create_check_constraint(op.f("ck_runs_run_kind"), "runs", f"kind IN ({allowed})")


def upgrade() -> None:
    op.create_table(
        "frappe_backups",
        sa.Column("site_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("partial", sa.Boolean(), nullable=False),
        sa.Column("encrypted", sa.Boolean(), nullable=False),
        sa.Column("taken_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("bytes", sa.BigInteger(), nullable=False),
        sa.Column("integrity", sa.String(length=16), nullable=False),
        sa.Column("integrity_detail", sa.Text(), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stats", sa.JSON(), nullable=False),
        sa.Column("offsite", sa.String(length=16), nullable=False),
        sa.Column("local_present", sa.Boolean(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["site_id"], ["frappe_sites.id"], name=op.f("fk_frappe_backups_site_id_frappe_sites"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_frappe_backups")),
        sa.UniqueConstraint("site_id", "name", name="uq_frappe_backups_site_name"),
    )
    op.create_index("ix_frappe_backups_site_taken", "frappe_backups", ["site_id", "taken_at"], unique=False)
    with op.batch_alter_table("frappe_sites") as b:
        b.add_column(sa.Column("backup_info", sa.JSON(), nullable=False, server_default=sa.text("'{}'")))
        b.add_column(sa.Column("last_restore_test", sa.JSON(), nullable=False, server_default=sa.text("'{}'")))
    _set_kinds(NEW_KINDS)


def downgrade() -> None:
    op.execute("DELETE FROM runs WHERE kind = 'restore_test'")
    _set_kinds(OLD_KINDS)
    with op.batch_alter_table("frappe_sites") as b:
        b.drop_column("last_restore_test")
        b.drop_column("backup_info")
    op.drop_index("ix_frappe_backups_site_taken", table_name="frappe_backups")
    op.drop_table("frappe_backups")
