"""The driver's road route of a trip, kept as an index for matching (ADR 0011).

The route from the trip's origin to its destination, without passengers, is stored
with its length and duration when the trip is created. Searches use it to find trips
passing near a passenger; limits are still checked against a fresh road route.
A trip created while the router was down has no route until it is filled in.

Revision ID: 20261205_0011
Revises: 20261204_0010
Create Date: 2026-12-05
"""

import geoalchemy2
import sqlalchemy as sa

from alembic import op

revision: str = "20261205_0011"
down_revision: str = "20261204_0010"
branch_labels: str | None = None
depends_on: str | None = None

ROUTE_COMPLETE = (
    "(route IS NULL) = (route_distance_m IS NULL)"
    " AND (route IS NULL) = (route_duration_s IS NULL)"
    " AND (route IS NULL) = (route_checked_at IS NULL)"
)


def upgrade() -> None:
    op.add_column(
        "trips",
        sa.Column(
            "route",
            geoalchemy2.Geography(geometry_type="LINESTRING", srid=4326, spatial_index=False),
            nullable=True,
        ),
    )
    op.add_column("trips", sa.Column("route_distance_m", sa.Float(), nullable=True))
    op.add_column("trips", sa.Column("route_duration_s", sa.Float(), nullable=True))
    op.add_column("trips", sa.Column("route_checked_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint("trip_route_complete", "trips", ROUTE_COMPLETE)
    op.create_check_constraint(
        "trip_route_metrics_valid",
        "trips",
        "route_distance_m IS NULL OR (route_distance_m >= 0 AND route_duration_s >= 0)",
    )
    op.create_index("ix_trips_route_gist", "trips", ["route"], postgresql_using="gist")


def downgrade() -> None:
    op.drop_index("ix_trips_route_gist", table_name="trips")
    op.drop_constraint("trip_route_metrics_valid", "trips", type_="check")
    op.drop_constraint("trip_route_complete", "trips", type_="check")
    op.drop_column("trips", "route_checked_at")
    op.drop_column("trips", "route_duration_s")
    op.drop_column("trips", "route_distance_m")
    op.drop_column("trips", "route")
