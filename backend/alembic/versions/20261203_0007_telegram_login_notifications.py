"""Sign in through Telegram and queue bot notifications.

Users may exist without email and password once they have a Telegram account;
booking events queue rows that a background sender turns into bot messages.

Revision ID: 20261203_0007
Revises: 20261202_0006
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "20261203_0007"
down_revision: str = "20261202_0006"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.alter_column("users", "email", existing_type=sa.String(320), nullable=True)
    op.alter_column("users", "password_hash", existing_type=sa.String(255), nullable=True)
    op.add_column("users", sa.Column("telegram_user_id", sa.BigInteger(), nullable=True))
    op.add_column("users", sa.Column("telegram_username", sa.String(32), nullable=True))
    op.create_unique_constraint("users_telegram_user_id_key", "users", ["telegram_user_id"])
    op.create_check_constraint(
        "users_has_login",
        "users",
        "(email IS NOT NULL AND password_hash IS NOT NULL) OR telegram_user_id IS NOT NULL",
    )

    op.create_table(
        "notifications",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("booking_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'sent', 'failed')", name="notification_status_valid"
        ),
        sa.CheckConstraint("attempts >= 0", name="notification_attempts_valid"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["booking_id"], ["bookings.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_notifications_user_id", "notifications", ["user_id"])
    op.create_index(
        "ix_notifications_due",
        "notifications",
        ["next_attempt_at"],
        postgresql_where=sa.text("status = 'pending'"),
    )


def downgrade() -> None:
    connection = op.get_bind()
    if connection.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM users WHERE email IS NULL)")):
        raise RuntimeError("Cannot downgrade: some users sign in only through Telegram")
    op.drop_index("ix_notifications_due", table_name="notifications")
    op.drop_index("ix_notifications_user_id", table_name="notifications")
    op.drop_table("notifications")
    op.drop_constraint("users_has_login", "users", type_="check")
    op.drop_constraint("users_telegram_user_id_key", "users", type_="unique")
    op.drop_column("users", "telegram_username")
    op.drop_column("users", "telegram_user_id")
    op.alter_column("users", "password_hash", existing_type=sa.String(255), nullable=False)
    op.alter_column("users", "email", existing_type=sa.String(320), nullable=False)
