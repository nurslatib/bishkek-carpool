"""Passenger walking limit for virtual stops (ADR 0009).

A passenger request states how long its rider is ready to walk to a pickup on the
driver's route and from a dropoff on it: 0, 3 or 5 minutes. Existing requests get 5.

Revision ID: 20261203_0009
Revises: 20261203_0008
Create Date: 2026-12-03
"""

import sqlalchemy as sa

from alembic import op

revision: str = "20261203_0009"
down_revision: str = "20261203_0008"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "passenger_requests",
        sa.Column("max_walk_minutes", sa.SmallInteger(), server_default="5", nullable=False),
    )
    op.create_check_constraint(
        "passenger_request_walk_minutes_valid",
        "passenger_requests",
        "max_walk_minutes IN (0, 3, 5)",
    )


def downgrade() -> None:
    op.drop_constraint("passenger_request_walk_minutes_valid", "passenger_requests", type_="check")
    op.drop_column("passenger_requests", "max_walk_minutes")
