"""access and accounts: forced password change, TOTP, sessions, per-client access (Phase 17)

Revision ID: 0020
Revises: 0019
Create Date: 2026-11-27

Existing engineers are assigned to every existing client, so nobody loses access on upgrade;
admins then narrow the assignments on the Users page.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("users") as b:
        b.add_column(sa.Column("must_change_password", sa.Boolean(), nullable=False, server_default=sa.false()))
        b.add_column(sa.Column("password_changed_at", sa.DateTime(timezone=True), nullable=True))
        b.add_column(sa.Column("totp_secret_enc", sa.LargeBinary(), nullable=True))
        b.add_column(sa.Column("totp_enabled_at", sa.DateTime(timezone=True), nullable=True))
        b.add_column(sa.Column("totp_last_step", sa.Integer(), nullable=True))
        b.add_column(sa.Column("recovery_code_hashes", sa.JSON(), nullable=True))
        b.add_column(sa.Column("mfa_failed_count", sa.Integer(), nullable=False, server_default="0"))
        b.add_column(sa.Column("mfa_locked_until", sa.DateTime(timezone=True), nullable=True))

    op.create_table(
        "user_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_reason", sa.String(length=64), nullable=True),
        sa.Column("auth_method", sa.String(length=16), nullable=False),
        sa.Column("mfa", sa.Boolean(), nullable=False),
        sa.Column("ip_address", sa.String(length=64), nullable=True),
        sa.Column("user_agent", sa.String(length=512), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_user_sessions_user_id_users"),
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_sessions")),
    )
    op.create_index(op.f("ix_user_sessions_user_id"), "user_sessions", ["user_id"])

    op.create_table(
        "user_client_access",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("client_id", sa.Uuid(), nullable=False),
        sa.Column("granted_by_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_user_client_access_user_id_users"),
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["client_id"], ["clients.id"], name=op.f("fk_user_client_access_client_id_clients"),
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["granted_by_id"], ["users.id"],
                                name=op.f("fk_user_client_access_granted_by_id_users"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("user_id", "client_id", name=op.f("pk_user_client_access")),
    )
    op.create_index(op.f("ix_user_client_access_client_id"), "user_client_access", ["client_id"])

    # Keep today's behaviour for existing engineers: assign them to every existing client.
    op.execute(
        "INSERT INTO user_client_access (user_id, client_id, created_at) "
        "SELECT u.id, c.id, CURRENT_TIMESTAMP FROM users u CROSS JOIN clients c WHERE u.role = 'engineer'"
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_user_client_access_client_id"), table_name="user_client_access")
    op.drop_table("user_client_access")
    op.drop_index(op.f("ix_user_sessions_user_id"), table_name="user_sessions")
    op.drop_table("user_sessions")
    with op.batch_alter_table("users") as b:
        for col in ("mfa_locked_until", "mfa_failed_count", "recovery_code_hashes", "totp_last_step",
                    "totp_enabled_at", "totp_secret_enc", "password_changed_at", "must_change_password"):
            b.drop_column(col)
