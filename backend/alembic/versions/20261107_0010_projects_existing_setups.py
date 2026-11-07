"""projects, project stages, existing (monitor-only) setups

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-07

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

def upgrade() -> None:
    op.create_table(
        "projects",
        sa.Column("client_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("created_by_id", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["client_id"], ["clients.id"], name=op.f("fk_projects_client_id_clients"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], name=op.f("fk_projects_created_by_id_users"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_projects")),
        sa.UniqueConstraint("client_id", "name", name="uq_projects_client_name"),
    )
    op.create_index(op.f("ix_projects_client_id"), "projects", ["client_id"], unique=False)
    op.create_table(
        "project_stages",
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("is_production", sa.Boolean(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], name=op.f("fk_project_stages_project_id_projects"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_project_stages")),
        sa.UniqueConstraint("project_id", "name", name="uq_project_stages_project_name"),
    )
    op.create_index(op.f("ix_project_stages_project_id"), "project_stages", ["project_id"], unique=False)
    with op.batch_alter_table("deployments") as b:
        b.add_column(sa.Column("kind", sa.String(length=16), nullable=False, server_default="install"))
        b.add_column(sa.Column("project_id", sa.Uuid(), nullable=True))
        b.add_column(sa.Column("stage_id", sa.Uuid(), nullable=True))
        b.add_column(sa.Column("bench_user", sa.String(length=64), nullable=True))
        b.add_column(sa.Column("bench_path", sa.String(length=255), nullable=True))
        b.add_column(sa.Column("discovery", sa.JSON(), nullable=True))
        b.create_check_constraint(op.f("ck_deployments_kind_valid"), "kind IN ('install', 'existing')")
        b.create_foreign_key(op.f("fk_deployments_project_id_projects"), "projects", ["project_id"], ["id"], ondelete="SET NULL")
        b.create_foreign_key(op.f("fk_deployments_stage_id_project_stages"), "project_stages", ["stage_id"], ["id"], ondelete="SET NULL")
        b.create_index(op.f("ix_deployments_project_id"), ["project_id"], unique=False)
        b.create_index(op.f("ix_deployments_stage_id"), ["stage_id"], unique=False)


def downgrade() -> None:
    # Without the kind column an existing setup would look like a Launchpad install, which could then
    # be planned with the full install playbook against a live client server. Remove them instead.
    op.execute("DELETE FROM deployments WHERE kind = 'existing'")
    with op.batch_alter_table("deployments") as b:
        b.drop_index(op.f("ix_deployments_stage_id"))
        b.drop_index(op.f("ix_deployments_project_id"))
        b.drop_constraint(op.f("fk_deployments_stage_id_project_stages"), type_="foreignkey")
        b.drop_constraint(op.f("fk_deployments_project_id_projects"), type_="foreignkey")
        b.drop_constraint(op.f("ck_deployments_kind_valid"), type_="check")
        for col in ("discovery", "bench_path", "bench_user", "stage_id", "project_id", "kind"):
            b.drop_column(col)
    op.drop_index(op.f("ix_project_stages_project_id"), table_name="project_stages")
    op.drop_table("project_stages")
    op.drop_index(op.f("ix_projects_client_id"), table_name="projects")
    op.drop_table("projects")
