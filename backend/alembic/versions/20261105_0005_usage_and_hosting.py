"""server hosting details + usage run kind (Phase 9 cost optimization)

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-05

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_KINDS = ("preflight", "plan", "execute", "verify")
NEW_KINDS = (*OLD_KINDS, "usage")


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
    with op.batch_alter_table("servers") as batch_op:
        batch_op.add_column(sa.Column("provider", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("region", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("instance_type", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("monthly_cost_usd", sa.Float(), nullable=True))
    _set_kinds(NEW_KINDS)


def downgrade() -> None:
    op.execute("DELETE FROM runs WHERE kind = 'usage'")
    _set_kinds(OLD_KINDS)
    with op.batch_alter_table("servers") as batch_op:
        batch_op.drop_column("monthly_cost_usd")
        batch_op.drop_column("instance_type")
        batch_op.drop_column("region")
        batch_op.drop_column("provider")
