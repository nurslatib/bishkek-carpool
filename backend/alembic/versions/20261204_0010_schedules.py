"""Recurring schedules and the evening batch matching (ADR 0010).

A driver's or passenger's schedule repeats one direction on chosen weekdays at a
local Asia/Bishkek time. Each day's ride becomes an ordinary trip or passenger
request linked back to its schedule (one per schedule and date). At 20:00 the
evening run matches tomorrow's trips and requests; its invitations hold a seat
until they expire (status ``expired``). A trip remembers whether its driver lets the
run invite passengers on their behalf. The driver's evening summary is a
notification about the trip rather than about a booking.

Revision ID: 20261204_0010
Revises: 20261203_0009
Create Date: 2026-12-04
"""

import geoalchemy2
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "20261204_0010"
down_revision: str = "20261203_0009"
branch_labels: str | None = None
depends_on: str | None = None

WEEKDAYS_VALID = (
    "cardinality(weekdays) BETWEEN 1 AND 7 AND weekdays <@ ARRAY[1, 2, 3, 4, 5, 6, 7]::smallint[]"
)


def _point(name: str) -> sa.Column:
    return sa.Column(
        name,
        geoalchemy2.Geography(geometry_type="POINT", srid=4326, spatial_index=False),
        nullable=False,
    )


def _hub(name: str) -> sa.Column:
    return sa.Column(
        name, postgresql.UUID(as_uuid=True), sa.ForeignKey("hubs.id", ondelete="RESTRICT")
    )


def _schedule_columns() -> list:
    return [
        sa.Column("weekdays", postgresql.ARRAY(sa.SmallInteger()), nullable=False),
        sa.Column("local_time", sa.Time(), nullable=False),
        sa.Column("status", sa.String(16), server_default="active", nullable=False),
        sa.Column("valid_until", sa.Date(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "trip_schedules",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "driver_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "vehicle_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("vehicles.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        _point("origin"),
        _point("destination"),
        sa.Column("origin_name", sa.String(120), nullable=False),
        sa.Column("destination_name", sa.String(120), nullable=False),
        _hub("origin_hub_id"),
        _hub("destination_hub_id"),
        sa.Column("offered_seats", sa.Integer(), nullable=False),
        sa.Column("max_detour_minutes", sa.Integer(), nullable=False),
        sa.Column("auto_invite", sa.Boolean(), server_default=sa.true(), nullable=False),
        *_schedule_columns(),
        sa.CheckConstraint("offered_seats BETWEEN 1 AND 8", name="trip_schedule_seats_1_8"),
        sa.CheckConstraint(
            "max_detour_minutes BETWEEN 0 AND 120", name="trip_schedule_detour_0_120"
        ),
        sa.CheckConstraint("status IN ('active', 'paused')", name="trip_schedule_status_valid"),
        sa.CheckConstraint(WEEKDAYS_VALID, name="trip_schedule_weekdays_valid"),
    )
    op.create_index("ix_trip_schedules_driver_id", "trip_schedules", ["driver_id"])

    op.create_table(
        "ride_schedules",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "passenger_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        _point("pickup"),
        _point("dropoff"),
        _hub("pickup_hub_id"),
        _hub("dropoff_hub_id"),
        sa.Column("requested_seats", sa.Integer(), nullable=False),
        sa.Column("max_walk_minutes", sa.SmallInteger(), server_default="5", nullable=False),
        *_schedule_columns(),
        sa.CheckConstraint("requested_seats BETWEEN 1 AND 8", name="ride_schedule_seats_1_8"),
        sa.CheckConstraint(
            "max_walk_minutes IN (0, 3, 5)", name="ride_schedule_walk_minutes_valid"
        ),
        sa.CheckConstraint("status IN ('active', 'paused')", name="ride_schedule_status_valid"),
        sa.CheckConstraint(WEEKDAYS_VALID, name="ride_schedule_weekdays_valid"),
    )
    op.create_index("ix_ride_schedules_passenger_id", "ride_schedules", ["passenger_id"])

    # One ride per schedule and date. Deleting a schedule keeps its rides.
    for table, schedules in (("trips", "trip_schedules"), ("passenger_requests", "ride_schedules")):
        op.add_column(table, sa.Column("schedule_id", postgresql.UUID(as_uuid=True)))
        op.add_column(table, sa.Column("schedule_date", sa.Date()))
        op.create_foreign_key(
            f"{table}_schedule_id_fkey",
            table,
            schedules,
            ["schedule_id"],
            ["id"],
            ondelete="SET NULL",
        )
        op.create_unique_constraint(
            f"uq_{table}_schedule_date", table, ["schedule_id", "schedule_date"]
        )
        op.create_check_constraint(
            f"{table}_schedule_has_date",
            table,
            "schedule_id IS NULL OR schedule_date IS NOT NULL",
        )
    op.add_column(
        "trips", sa.Column("auto_invite", sa.Boolean(), server_default=sa.true(), nullable=False)
    )

    op.add_column("bookings", sa.Column("expires_at", sa.DateTime(timezone=True)))
    op.drop_constraint("booking_status_valid", "bookings", type_="check")
    op.create_check_constraint(
        "booking_status_valid",
        "bookings",
        "status IN ('pending', 'confirmed', 'rejected', 'cancelled', 'expired')",
    )
    op.create_check_constraint(
        "booking_expiry_only_invitations",
        "bookings",
        "expires_at IS NULL OR initiated_by = 'driver'",
    )
    op.create_index(
        "ix_bookings_pending_expiry",
        "bookings",
        ["expires_at"],
        postgresql_where=sa.text("status = 'pending' AND expires_at IS NOT NULL"),
    )

    op.alter_column(
        "notifications", "booking_id", existing_type=postgresql.UUID(as_uuid=True), nullable=True
    )
    op.add_column(
        "notifications",
        sa.Column(
            "trip_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("trips.id", ondelete="RESTRICT", name="notifications_trip_id_fkey"),
        ),
    )
    op.create_check_constraint(
        "notification_one_subject", "notifications", "(booking_id IS NULL) <> (trip_id IS NULL)"
    )

    op.create_table(
        "evening_runs",
        # The date whose rides were matched, i.e. the day after the evening.
        sa.Column("run_date", sa.Date(), primary_key=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("trips", sa.Integer(), server_default="0", nullable=False),
        sa.Column("invitations", sa.Integer(), server_default="0", nullable=False),
    )
    op.create_table(
        "evening_results",
        sa.Column(
            "trip_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("trips.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
        sa.Column(
            "run_date",
            sa.Date(),
            sa.ForeignKey("evening_runs.run_date", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("auto_invite", sa.Boolean(), nullable=False),
        sa.Column("proposed", sa.Integer(), nullable=False),
        sa.Column("invited", sa.Integer(), nullable=False),
        sa.Column("reason", sa.String(32), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "proposed >= 0 AND invited BETWEEN 0 AND proposed", name="evening_result_counts_valid"
        ),
    )
    op.create_index("ix_evening_results_run_date", "evening_results", ["run_date"])


def downgrade() -> None:
    bind = op.get_bind()
    if bind.execute(
        sa.text("SELECT EXISTS (SELECT 1 FROM bookings WHERE status = 'expired')")
    ).scalar():
        raise RuntimeError("Expired invitations exist; the old schema cannot represent them")
    op.drop_index("ix_evening_results_run_date", table_name="evening_results")
    op.drop_table("evening_results")
    op.drop_table("evening_runs")

    # Evening summaries are queue rows about trips; the old queue knows only bookings.
    op.execute("DELETE FROM notifications WHERE trip_id IS NOT NULL")
    op.drop_constraint("notification_one_subject", "notifications", type_="check")
    op.drop_constraint("notifications_trip_id_fkey", "notifications", type_="foreignkey")
    op.drop_column("notifications", "trip_id")
    op.alter_column(
        "notifications", "booking_id", existing_type=postgresql.UUID(as_uuid=True), nullable=False
    )

    op.drop_index("ix_bookings_pending_expiry", table_name="bookings")
    op.drop_constraint("booking_expiry_only_invitations", "bookings", type_="check")
    op.drop_constraint("booking_status_valid", "bookings", type_="check")
    op.create_check_constraint(
        "booking_status_valid",
        "bookings",
        "status IN ('pending', 'confirmed', 'rejected', 'cancelled')",
    )
    op.drop_column("bookings", "expires_at")

    op.drop_column("trips", "auto_invite")
    for table in ("trips", "passenger_requests"):
        op.drop_constraint(f"{table}_schedule_has_date", table, type_="check")
        op.drop_constraint(f"uq_{table}_schedule_date", table, type_="unique")
        op.drop_constraint(f"{table}_schedule_id_fkey", table, type_="foreignkey")
        op.drop_column(table, "schedule_date")
        op.drop_column(table, "schedule_id")

    op.drop_index("ix_ride_schedules_passenger_id", table_name="ride_schedules")
    op.drop_table("ride_schedules")
    op.drop_index("ix_trip_schedules_driver_id", table_name="trip_schedules")
    op.drop_table("trip_schedules")
