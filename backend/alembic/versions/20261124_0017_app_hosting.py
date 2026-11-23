"""app hosting: hosting setups, apps, releases, add-ons, app states, deploy key (Phase 18)

Revision ID: 0017
Revises: 0016
Create Date: 2026-11-24

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_KINDS = ("preflight", "plan", "execute", "verify", "usage", "restore_test", "security_scan",
             "harden_plan", "harden", "patch_plan", "patch")
NEW_KINDS = (*OLD_KINDS, "app_deploy", "app_action")


def _kind(values):
    return sa.Enum(*values, name="run_kind", native_enum=False, create_constraint=True, length=32)


def _set(kinds, dep_kinds) -> None:
    allowed_dep = ", ".join(f"'{v}'" for v in dep_kinds)
    if op.get_bind().dialect.name == "sqlite":
        with op.batch_alter_table("runs", recreate="always") as b:
            b.alter_column("kind", existing_type=_kind(OLD_KINDS if kinds == NEW_KINDS else NEW_KINDS),
                           type_=_kind(kinds), existing_nullable=False)
        with op.batch_alter_table("deployments", recreate="always") as b:
            b.drop_constraint(op.f("ck_deployments_kind_valid"), type_="check")
            b.create_check_constraint(op.f("ck_deployments_kind_valid"), f"kind IN ({allowed_dep})")
    else:
        op.drop_constraint(op.f("ck_runs_run_kind"), "runs", type_="check")
        allowed = ", ".join(f"'{v}'" for v in kinds)
        op.create_check_constraint(op.f("ck_runs_run_kind"), "runs", f"kind IN ({allowed})")
        op.drop_constraint(op.f("ck_deployments_kind_valid"), "deployments", type_="check")
        op.create_check_constraint(op.f("ck_deployments_kind_valid"), "deployments", f"kind IN ({allowed_dep})")


def _ts():
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    ]


def upgrade() -> None:
    _set(NEW_KINDS, ("install", "existing", "hosting"))
    with op.batch_alter_table("clients") as b:
        b.add_column(sa.Column("git_deploy_public_key", sa.Text(), nullable=True))

    op.create_table(
        "hosting_apps",
        sa.Column("client_id", sa.Uuid(), nullable=False),
        sa.Column("deployment_id", sa.Uuid(), nullable=False),
        sa.Column("server_id", sa.Uuid(), nullable=False),
        sa.Column("parent_app_id", sa.Uuid(), nullable=True),
        sa.Column("preview_key", sa.String(64), nullable=True),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("repo_url", sa.String(512), nullable=False),
        sa.Column("branch", sa.String(255), nullable=False),
        sa.Column("platform", sa.String(16), nullable=False),
        sa.Column("root_dir", sa.String(255), nullable=False),
        sa.Column("install_command", sa.String(500), nullable=True),
        sa.Column("build_command", sa.String(500), nullable=True),
        sa.Column("start_command", sa.String(500), nullable=True),
        sa.Column("output_dir", sa.String(255), nullable=True),
        sa.Column("runtime_version", sa.String(16), nullable=True),
        sa.Column("container_port", sa.Integer(), nullable=False),
        sa.Column("host_port", sa.Integer(), nullable=False),
        sa.Column("active_slot", sa.Integer(), nullable=True),
        sa.Column("domains", sa.JSON(), nullable=False),
        sa.Column("cpu_limit", sa.Float(), nullable=False),
        sa.Column("memory_mb", sa.Integer(), nullable=False),
        sa.Column("health_path", sa.String(255), nullable=False),
        sa.Column("env_meta", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("current_release_id", sa.Uuid(), nullable=True),
        sa.Column("auto_deploy", sa.Boolean(), nullable=False),
        sa.Column("previews_enabled", sa.Boolean(), nullable=False),
        sa.Column("preview_domain", sa.String(255), nullable=True),
        sa.Column("created_by_id", sa.Uuid(), nullable=True),
        *_ts(),
        sa.ForeignKeyConstraint(["client_id"], ["clients.id"], name=op.f("fk_hosting_apps_client_id_clients"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["deployment_id"], ["deployments.id"], name=op.f("fk_hosting_apps_deployment_id_deployments"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["server_id"], ["servers.id"], name=op.f("fk_hosting_apps_server_id_servers"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["parent_app_id"], ["hosting_apps.id"], name=op.f("fk_hosting_apps_parent_app_id_hosting_apps"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], name=op.f("fk_hosting_apps_created_by_id_users"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_hosting_apps")),
    )
    for col in ("client_id", "deployment_id", "server_id", "parent_app_id", "status"):
        op.create_index(op.f(f"ix_hosting_apps_{col}"), "hosting_apps", [col], unique=False)

    op.create_table(
        "hosting_releases",
        sa.Column("app_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("branch", sa.String(255), nullable=False),
        sa.Column("commit_sha", sa.String(64), nullable=True),
        sa.Column("image_tag", sa.String(64), nullable=False),
        sa.Column("rollback_of_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("trigger", sa.String(16), nullable=False),
        sa.Column("requested_by_id", sa.Uuid(), nullable=True),
        sa.Column("live_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        *_ts(),
        sa.ForeignKeyConstraint(["app_id"], ["hosting_apps.id"], name=op.f("fk_hosting_releases_app_id_hosting_apps"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], name=op.f("fk_hosting_releases_run_id_runs"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["requested_by_id"], ["users.id"], name=op.f("fk_hosting_releases_requested_by_id_users"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_hosting_releases")),
    )
    op.create_index(op.f("ix_hosting_releases_app_id"), "hosting_releases", ["app_id"], unique=False)
    op.create_index(op.f("ix_hosting_releases_status"), "hosting_releases", ["status"], unique=False)

    op.create_table(
        "hosting_addons",
        sa.Column("app_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        *_ts(),
        sa.ForeignKeyConstraint(["app_id"], ["hosting_apps.id"], name=op.f("fk_hosting_addons_app_id_hosting_apps"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_hosting_addons")),
    )
    op.create_index(op.f("ix_hosting_addons_app_id"), "hosting_addons", ["app_id"], unique=False)

    op.create_table(
        "hosting_app_states",
        sa.Column("app_id", sa.Uuid(), nullable=False),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("running", sa.Boolean(), nullable=False),
        sa.Column("healthy", sa.Boolean(), nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("cpu_pct", sa.Float(), nullable=True),
        sa.Column("mem_mb", sa.Float(), nullable=True),
        sa.Column("restarts", sa.Integer(), nullable=True),
        sa.Column("detail", sa.Text(), nullable=True),
        *_ts(),
        sa.ForeignKeyConstraint(["app_id"], ["hosting_apps.id"], name=op.f("fk_hosting_app_states_app_id_hosting_apps"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_hosting_app_states")),
        sa.UniqueConstraint("app_id", name=op.f("uq_hosting_app_states_app_id")),
    )


def downgrade() -> None:
    op.drop_table("hosting_app_states")
    op.drop_table("hosting_addons")
    op.drop_table("hosting_releases")
    op.drop_table("hosting_apps")
    with op.batch_alter_table("clients") as b:
        b.drop_column("git_deploy_public_key")
    op.execute("DELETE FROM runs WHERE kind IN ('app_deploy', 'app_action')")
    op.execute("DELETE FROM deployments WHERE kind = 'hosting'")
    _set(OLD_KINDS, ("install", "existing"))
