"""Shield: sign-in locations, exposure scans, code checks, suppressions, score history (Phase 20)

Revision ID: 0021
Revises: 0020
Create Date: 2026-11-27
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _ts() -> list:
    return [sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False)]


def _fk(col: str, table: str, ondelete: str, nullable: bool = True) -> sa.Column:
    return sa.Column(col, sa.Uuid(), sa.ForeignKey(f"{table}.id", ondelete=ondelete), nullable=nullable)


def upgrade() -> None:
    with op.batch_alter_table("user_sessions") as b:
        b.add_column(sa.Column("geo", sa.JSON(), nullable=True))
        b.add_column(sa.Column("new_location", sa.Boolean(), nullable=False, server_default=sa.false()))
    with op.batch_alter_table("hosting_apps") as b:
        b.add_column(sa.Column("code_checks", sa.Boolean(), nullable=False, server_default=sa.true()))
        b.add_column(sa.Column("dast_enabled", sa.Boolean(), nullable=False, server_default=sa.false()))

    op.create_table(
        "shield_scan_targets",
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("client_id", "clients", "CASCADE", False),
        sa.Column("address", sa.String(255), nullable=False),
        sa.Column("label", sa.String(255), nullable=True),
        sa.Column("expected_ports", sa.JSON(), nullable=False),
        _fk("authorised_by_id", "users", "SET NULL"),
        sa.Column("authorised_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reference", sa.String(500), nullable=False),
        *_ts(),
        sa.PrimaryKeyConstraint("id", name="pk_shield_scan_targets"),
        sa.UniqueConstraint("client_id", "address", name="uq_shield_scan_targets_client_address"),
    )
    op.create_index("ix_shield_scan_targets_client_id", "shield_scan_targets", ["client_id"])

    op.create_table(
        "shield_exposure_scans",
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("client_id", "clients", "CASCADE", False),
        _fk("server_id", "servers", "SET NULL"),
        _fk("target_id", "shield_scan_targets", "SET NULL"),
        sa.Column("address", sa.String(255), nullable=False),
        sa.Column("ip", sa.String(64), nullable=False),
        sa.Column("profile", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("trigger", sa.String(16), nullable=False),
        _fk("requested_by_id", "users", "SET NULL"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ports", sa.JSON(), nullable=False),
        sa.Column("findings", sa.JSON(), nullable=False),
        sa.Column("changes", sa.JSON(), nullable=False),
        sa.Column("summary", sa.JSON(), nullable=False),
        sa.Column("scanner", sa.String(64), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        *_ts(),
        sa.PrimaryKeyConstraint("id", name="pk_shield_exposure_scans"),
    )
    for col in ("client_id", "server_id", "ip", "status"):
        op.create_index(f"ix_shield_exposure_scans_{col}", "shield_exposure_scans", [col])

    op.create_table(
        "shield_scan_schedules",
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("client_id", "clients", "CASCADE", False),
        sa.Column("frequency", sa.String(16), nullable=False),
        sa.Column("profile", sa.String(16), nullable=False),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        _fk("updated_by_id", "users", "SET NULL"),
        *_ts(),
        sa.PrimaryKeyConstraint("id", name="pk_shield_scan_schedules"),
        sa.UniqueConstraint("client_id", name="uq_shield_scan_schedules_client_id"),
    )

    op.create_table(
        "shield_code_checks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        _fk("client_id", "clients", "CASCADE", False),
        sa.Column("kind", sa.String(16), nullable=False),
        _fk("app_id", "hosting_apps", "CASCADE"),
        _fk("release_id", "hosting_releases", "SET NULL"),
        _fk("deployment_id", "deployments", "CASCADE"),
        _fk("run_id", "runs", "SET NULL"),
        _fk("infra_run_id", "infra_runs", "SET NULL"),
        sa.Column("subject", sa.String(500), nullable=False),
        sa.Column("subject_key", sa.String(255), nullable=False),
        sa.Column("commit_sha", sa.String(64), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("findings", sa.JSON(), nullable=False),
        sa.Column("tools", sa.JSON(), nullable=False),
        sa.Column("sbom", sa.JSON(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_shield_code_checks"),
    )
    for col in ("created_at", "client_id", "kind", "app_id", "deployment_id", "subject_key"):
        op.create_index(f"ix_shield_code_checks_{col}", "shield_code_checks", [col])

    op.create_table(
        "shield_suppressions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        _fk("client_id", "clients", "CASCADE", False),
        sa.Column("subject_key", sa.String(255), nullable=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("reason", sa.String(1000), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        _fk("created_by_id", "users", "SET NULL"),
        sa.PrimaryKeyConstraint("id", name="pk_shield_suppressions"),
    )
    op.create_index("ix_shield_suppressions_client_id", "shield_suppressions", ["client_id"])
    op.create_index("ix_shield_suppressions_fingerprint", "shield_suppressions", ["fingerprint"])

    op.create_table(
        "shield_scores",
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("client_id", "clients", "CASCADE", False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("score", sa.Integer(), nullable=True),
        sa.Column("parts", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_shield_scores"),
        sa.UniqueConstraint("client_id", "day", name="uq_shield_scores_client_day"),
    )
    op.create_index("ix_shield_scores_client_id", "shield_scores", ["client_id"])


def downgrade() -> None:
    for t in ("shield_scores", "shield_suppressions", "shield_code_checks", "shield_scan_schedules",
              "shield_exposure_scans", "shield_scan_targets"):
        op.drop_table(t)
    with op.batch_alter_table("hosting_apps") as b:
        b.drop_column("dast_enabled")
        b.drop_column("code_checks")
    with op.batch_alter_table("user_sessions") as b:
        b.drop_column("new_location")
        b.drop_column("geo")
