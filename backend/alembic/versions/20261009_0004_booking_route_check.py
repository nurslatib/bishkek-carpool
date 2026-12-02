"""Record road-check quality and detour metrics on booking requests.

Revision ID: 20261009_0004
Revises: 20261009_0003
Create Date: 2026-10-09
"""

import sqlalchemy as sa

from alembic import op

revision: str = "20261009_0004"
down_revision: str = "20261009_0003"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "bookings",
        sa.Column("route_quality", sa.String(16), server_default="preliminary", nullable=False),
    )
    op.add_column("bookings", sa.Column("detour_minutes", sa.Float(), nullable=True))
    op.add_column("bookings", sa.Column("detour_distance_m", sa.Float(), nullable=True))
    op.add_column(
        "bookings", sa.Column("routing_checked_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_check_constraint(
        "booking_route_quality_valid",
        "bookings",
        "route_quality IN ('preliminary', 'road_checked')",
    )
    op.create_check_constraint(
        "booking_route_check_consistent",
        "bookings",
        "(route_quality = 'preliminary' AND detour_minutes IS NULL AND "
        "detour_distance_m IS NULL AND routing_checked_at IS NULL) OR "
        "(route_quality = 'road_checked' AND detour_minutes >= 0 AND "
        "detour_distance_m >= 0 AND routing_checked_at IS NOT NULL)",
    )


def downgrade() -> None:
    op.drop_constraint("booking_route_check_consistent", "bookings", type_="check")
    op.drop_constraint("booking_route_quality_valid", "bookings", type_="check")
    op.drop_column("bookings", "routing_checked_at")
    op.drop_column("bookings", "detour_distance_m")
    op.drop_column("bookings", "detour_minutes")
    op.drop_column("bookings", "route_quality")
