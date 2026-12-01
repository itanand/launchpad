"""client portal: client users, launch policies, portal requests, site uptime, site usage (Phase 21)

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-01
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_ROLES = ("admin", "engineer")
NEW_ROLES = ("admin", "engineer", "client_admin", "client_viewer")


def _role(values):
    return sa.Enum(*values, name="user_role", native_enum=False, create_constraint=True, length=32)


def _set_roles(values) -> None:
    if op.get_bind().dialect.name == "sqlite":
        with op.batch_alter_table("users", recreate="always") as b:
            b.alter_column("role", existing_type=_role(OLD_ROLES if values == NEW_ROLES else NEW_ROLES),
                           type_=_role(values), existing_nullable=False)
    else:
        op.drop_constraint(op.f("ck_users_user_role"), "users", type_="check")
        allowed = ", ".join(f"'{v}'" for v in values)
        op.create_check_constraint(op.f("ck_users_user_role"), "users", f"role IN ({allowed})")


def upgrade() -> None:
    _set_roles(NEW_ROLES)
    with op.batch_alter_table("users") as b:
        b.add_column(sa.Column("client_id", sa.Uuid(), nullable=True))
        b.add_column(sa.Column("invited_by_id", sa.Uuid(), nullable=True))
        b.create_index("ix_users_client_id", ["client_id"])
        b.create_foreign_key(op.f("fk_users_client_id_clients"), "clients", ["client_id"], ["id"], ondelete="CASCADE")
        b.create_foreign_key(op.f("fk_users_invited_by_id_users"), "users", ["invited_by_id"], ["id"], ondelete="SET NULL")

    with op.batch_alter_table("frappe_sites") as b:
        b.add_column(sa.Column("usage", sa.JSON(), nullable=False, server_default="{}"))

    op.create_table(
        "launch_policies",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("deployment_id", sa.Uuid(), nullable=False),
        sa.Column("client_id", sa.Uuid(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("label", sa.String(length=100), nullable=False),
        sa.Column("allowed_apps", sa.JSON(), nullable=False),
        sa.Column("max_sites", sa.Integer(), nullable=False),
        sa.Column("min_free_disk_gb", sa.Integer(), nullable=False),
        sa.Column("parent_domains", sa.JSON(), nullable=False),
        sa.Column("allow_custom_domains", sa.Boolean(), nullable=False),
        sa.Column("allow_app_install", sa.Boolean(), nullable=False),
        sa.Column("allow_site_delete", sa.Boolean(), nullable=False),
        sa.Column("run_anytime", sa.Boolean(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("approved_by_id", sa.Uuid(), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("dns_check", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["deployment_id"], ["deployments.id"],
                                name=op.f("fk_launch_policies_deployment_id_deployments"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["client_id"], ["clients.id"], name=op.f("fk_launch_policies_client_id_clients"),
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["approved_by_id"], ["users.id"], name=op.f("fk_launch_policies_approved_by_id_users"),
                                ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_launch_policies")),
        sa.UniqueConstraint("deployment_id", name=op.f("uq_launch_policies_deployment_id")),
    )
    op.create_index("ix_launch_policies_client_id", "launch_policies", ["client_id"])

    op.create_table(
        "portal_requests",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("client_id", sa.Uuid(), nullable=False),
        sa.Column("deployment_id", sa.Uuid(), nullable=False),
        sa.Column("policy_id", sa.Uuid(), nullable=True),
        sa.Column("policy_revision", sa.Integer(), nullable=True),
        sa.Column("op", sa.String(length=24), nullable=False),
        sa.Column("site_name", sa.String(length=255), nullable=False),
        sa.Column("params", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("plan_run_id", sa.Uuid(), nullable=True),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("requested_by_id", sa.Uuid(), nullable=True),
        sa.Column("retried_from_id", sa.Uuid(), nullable=True),
        sa.Column("retried_by_id", sa.Uuid(), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("email", sa.JSON(), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["client_id"], ["clients.id"], name=op.f("fk_portal_requests_client_id_clients"),
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["deployment_id"], ["deployments.id"],
                                name=op.f("fk_portal_requests_deployment_id_deployments"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["policy_id"], ["launch_policies.id"],
                                name=op.f("fk_portal_requests_policy_id_launch_policies"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["plan_run_id"], ["runs.id"], name=op.f("fk_portal_requests_plan_run_id_runs"),
                                ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], name=op.f("fk_portal_requests_run_id_runs"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["requested_by_id"], ["users.id"], name=op.f("fk_portal_requests_requested_by_id_users"),
                                ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["retried_from_id"], ["portal_requests.id"],
                                name=op.f("fk_portal_requests_retried_from_id_portal_requests"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["retried_by_id"], ["users.id"], name=op.f("fk_portal_requests_retried_by_id_users"),
                                ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_portal_requests")),
    )
    op.create_index("ix_portal_requests_client_id", "portal_requests", ["client_id"])
    op.create_index("ix_portal_requests_deployment_id", "portal_requests", ["deployment_id"])
    op.create_index("ix_portal_requests_site_name", "portal_requests", ["site_name"])
    op.create_index("ix_portal_requests_status", "portal_requests", ["status"])

    op.create_table(
        "site_uptime",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("deployment_id", sa.Uuid(), nullable=False),
        sa.Column("site_name", sa.String(length=255), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("checks", sa.Integer(), nullable=False),
        sa.Column("ok", sa.Integer(), nullable=False),
        sa.Column("last_ok", sa.Boolean(), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["deployment_id"], ["deployments.id"],
                                name=op.f("fk_site_uptime_deployment_id_deployments"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_site_uptime")),
        sa.UniqueConstraint("deployment_id", "site_name", "day", name="uq_site_uptime_dep_site_day"),
    )
    op.create_index("ix_site_uptime_deployment_id", "site_uptime", ["deployment_id"])


def downgrade() -> None:
    op.drop_table("site_uptime")
    op.drop_table("portal_requests")
    op.drop_table("launch_policies")
    with op.batch_alter_table("frappe_sites") as b:
        b.drop_column("usage")
    op.execute("DELETE FROM users WHERE role IN ('client_admin', 'client_viewer')")
    with op.batch_alter_table("users") as b:
        b.drop_constraint(op.f("fk_users_invited_by_id_users"), type_="foreignkey")
        b.drop_constraint(op.f("fk_users_client_id_clients"), type_="foreignkey")
        b.drop_index("ix_users_client_id")
        b.drop_column("invited_by_id")
        b.drop_column("client_id")
    _set_roles(OLD_ROLES)
