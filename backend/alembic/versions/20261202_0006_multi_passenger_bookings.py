"""Allow several confirmed bookings per trip and driver invitations.

Replaces the one-confirmed-booking-per-trip index with a seat-capacity trigger and
links driver invitations to the passenger request they answer.

Revision ID: 20261202_0006
Revises: 20261012_0005
Create Date: 2026-12-02
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "20261202_0006"
down_revision: str = "20261012_0005"
branch_labels: str | None = None
depends_on: str | None = None

CAPACITY_FUNCTION = """
CREATE FUNCTION bookings_enforce_trip_capacity() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    capacity integer;
    taken integer;
BEGIN
    IF NEW.status <> 'confirmed' THEN
        RETURN NEW;
    END IF;
    -- Serialises concurrent confirmations of the same trip, like the service does.
    SELECT offered_seats INTO capacity FROM trips WHERE id = NEW.trip_id FOR UPDATE;
    SELECT COALESCE(SUM(requested_seats), 0) INTO taken
      FROM bookings
     WHERE trip_id = NEW.trip_id AND status = 'confirmed' AND id <> NEW.id;
    IF taken + NEW.requested_seats > capacity THEN
        RAISE EXCEPTION 'confirmed seats exceed trip capacity'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
"""


def upgrade() -> None:
    op.drop_index("uq_bookings_one_confirmed_per_trip", table_name="bookings")
    op.add_column(
        "bookings",
        sa.Column("initiated_by", sa.String(16), server_default="passenger", nullable=False),
    )
    op.add_column(
        "bookings",
        sa.Column("passenger_request_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "bookings_passenger_request_id_fkey",
        "bookings",
        "passenger_requests",
        ["passenger_request_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_check_constraint(
        "booking_initiator_valid", "bookings", "initiated_by IN ('passenger', 'driver')"
    )
    op.create_check_constraint(
        "booking_invitation_has_request",
        "bookings",
        "initiated_by = 'passenger' OR passenger_request_id IS NOT NULL",
    )
    op.create_index("ix_bookings_passenger_request_id", "bookings", ["passenger_request_id"])
    op.create_index(
        "uq_bookings_one_confirmed_per_request",
        "bookings",
        ["passenger_request_id"],
        unique=True,
        postgresql_where=sa.text("status = 'confirmed'"),
    )
    op.execute(CAPACITY_FUNCTION)
    op.execute(
        "CREATE TRIGGER bookings_trip_capacity "
        "BEFORE INSERT OR UPDATE OF status, requested_seats, trip_id ON bookings "
        "FOR EACH ROW EXECUTE FUNCTION bookings_enforce_trip_capacity()"
    )


def downgrade() -> None:
    # Refuse rather than silently turn invitations into passenger requests or drop
    # confirmed passengers: the old schema cannot represent either.
    bind = op.get_bind()
    if bind.execute(
        sa.text("SELECT EXISTS (SELECT 1 FROM bookings WHERE initiated_by = 'driver')")
    ).scalar():
        raise RuntimeError("Driver invitations exist; resolve them before downgrading")
    op.execute("DROP TRIGGER bookings_trip_capacity ON bookings")
    op.execute("DROP FUNCTION bookings_enforce_trip_capacity()")
    op.drop_index("uq_bookings_one_confirmed_per_request", table_name="bookings")
    op.drop_index("ix_bookings_passenger_request_id", table_name="bookings")
    op.drop_constraint("booking_invitation_has_request", "bookings", type_="check")
    op.drop_constraint("booking_initiator_valid", "bookings", type_="check")
    op.drop_constraint("bookings_passenger_request_id_fkey", "bookings", type_="foreignkey")
    op.drop_column("bookings", "passenger_request_id")
    op.drop_column("bookings", "initiated_by")
    # Fails if a trip already has several confirmed bookings, which is intended.
    op.create_index(
        "uq_bookings_one_confirmed_per_trip",
        "bookings",
        ["trip_id"],
        unique=True,
        postgresql_where=sa.text("status = 'confirmed'"),
    )
