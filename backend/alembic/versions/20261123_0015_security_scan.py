"""security_scan run kind (Phase 19A)

Revision ID: 0015
Revises: 0014
Create Date: 2026-11-23

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_KINDS = ("preflight", "plan", "execute", "verify", "usage", "restore_test")
NEW_KINDS = (*OLD_KINDS, "security_scan")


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
    _set_kinds(NEW_KINDS)


def downgrade() -> None:
    op.execute("DELETE FROM runs WHERE kind = 'security_scan'")
    _set_kinds(OLD_KINDS)
