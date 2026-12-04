"""Hubs: shared ride ends such as universities, and arrival deadlines.

A trip or a passenger request may start or end at a hub. A ride to a hub is
planned by the time it must arrive there (``arrive_by``) instead of a pickup
time; for trips the departure time is derived from it (ADR 0008).

Revision ID: 20261203_0008
Revises: 20261203_0007
Create Date: 2026-12-03
"""

import geoalchemy2
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "20261203_0008"
down_revision: str = "20261203_0007"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "hubs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("code", sa.String(32), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("short_name", sa.String(60), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column(
            "location",
            geoalchemy2.Geography(geometry_type="POINT", srid=4326, spatial_index=False),
            nullable=False,
        ),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("kind IN ('university', 'business_center')", name="hub_kind_valid"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("code"),
    )

    op.add_column("trips", sa.Column("origin_hub_id", postgresql.UUID(as_uuid=True)))
    op.add_column("trips", sa.Column("destination_hub_id", postgresql.UUID(as_uuid=True)))
    op.add_column("trips", sa.Column("arrive_by", sa.DateTime(timezone=True)))
    op.create_foreign_key(
        "trips_origin_hub_id_fkey", "trips", "hubs", ["origin_hub_id"], ["id"], ondelete="RESTRICT"
    )
    op.create_foreign_key(
        "trips_destination_hub_id_fkey",
        "trips",
        "hubs",
        ["destination_hub_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_check_constraint(
        "trip_arrive_by_iff_hub", "trips", "(arrive_by IS NULL) = (destination_hub_id IS NULL)"
    )
    op.create_check_constraint(
        "trip_arrives_after_departure", "trips", "arrive_by IS NULL OR arrive_by >= departure_at"
    )
    op.create_index(
        "ix_trips_destination_hub_arrival", "trips", ["destination_hub_id", "arrive_by"]
    )
    op.create_index("ix_trips_origin_hub_departure", "trips", ["origin_hub_id", "departure_at"])

    op.alter_column(
        "passenger_requests",
        "desired_departure_at",
        existing_type=sa.DateTime(timezone=True),
        nullable=True,
    )
    op.add_column("passenger_requests", sa.Column("pickup_hub_id", postgresql.UUID(as_uuid=True)))
    op.add_column("passenger_requests", sa.Column("dropoff_hub_id", postgresql.UUID(as_uuid=True)))
    op.add_column("passenger_requests", sa.Column("arrive_by", sa.DateTime(timezone=True)))
    op.create_foreign_key(
        "passenger_requests_pickup_hub_id_fkey",
        "passenger_requests",
        "hubs",
        ["pickup_hub_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "passenger_requests_dropoff_hub_id_fkey",
        "passenger_requests",
        "hubs",
        ["dropoff_hub_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_check_constraint(
        "passenger_request_one_time",
        "passenger_requests",
        "(desired_departure_at IS NULL) <> (arrive_by IS NULL)",
    )
    op.create_check_constraint(
        "passenger_request_arrive_by_iff_hub",
        "passenger_requests",
        "(arrive_by IS NULL) = (dropoff_hub_id IS NULL)",
    )
    op.create_index(
        "ix_passenger_requests_dropoff_hub_arrival",
        "passenger_requests",
        ["dropoff_hub_id", "arrive_by"],
    )


def downgrade() -> None:
    connection = op.get_bind()
    deadline_only = connection.scalar(
        sa.text("SELECT count(*) FROM passenger_requests WHERE desired_departure_at IS NULL")
    )
    if deadline_only:
        raise RuntimeError(
            "Cannot downgrade: passenger requests with only an arrival deadline exist; "
            "the previous schema requires a pickup time."
        )

    op.drop_index("ix_passenger_requests_dropoff_hub_arrival", table_name="passenger_requests")
    op.drop_constraint("passenger_request_arrive_by_iff_hub", "passenger_requests", type_="check")
    op.drop_constraint("passenger_request_one_time", "passenger_requests", type_="check")
    op.drop_column("passenger_requests", "arrive_by")
    op.drop_column("passenger_requests", "dropoff_hub_id")
    op.drop_column("passenger_requests", "pickup_hub_id")
    op.alter_column(
        "passenger_requests",
        "desired_departure_at",
        existing_type=sa.DateTime(timezone=True),
        nullable=False,
    )

    op.drop_index("ix_trips_origin_hub_departure", table_name="trips")
    op.drop_index("ix_trips_destination_hub_arrival", table_name="trips")
    op.drop_constraint("trip_arrives_after_departure", "trips", type_="check")
    op.drop_constraint("trip_arrive_by_iff_hub", "trips", type_="check")
    op.drop_column("trips", "arrive_by")
    op.drop_column("trips", "destination_hub_id")
    op.drop_column("trips", "origin_hub_id")
    op.drop_table("hubs")
