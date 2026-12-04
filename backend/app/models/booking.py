import uuid
from datetime import datetime
from enum import StrEnum

from geoalchemy2 import Geography
from sqlalchemy import CheckConstraint, DateTime, Float, ForeignKey, Index, String, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class BookingStatus(StrEnum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    # An evening invitation nobody accepted in time (ADR 0010).
    EXPIRED = "expired"


class BookingInitiator(StrEnum):
    """Who created the booking; the other participant confirms or rejects it."""

    PASSENGER = "passenger"
    DRIVER = "driver"


class Booking(Base):
    """A seat request on a trip.

    Confirmed seats of a trip never exceed ``trips.offered_seats``: besides the service
    check under the trip row lock, the ``bookings_trip_capacity`` trigger (migration
    ``20261202_0006``) enforces it in PostgreSQL.
    """

    __tablename__ = "bookings"
    __table_args__ = (
        CheckConstraint("requested_seats BETWEEN 1 AND 8", name="booking_seats_1_8"),
        CheckConstraint(
            "status IN ('pending', 'confirmed', 'rejected', 'cancelled', 'expired')",
            name="booking_status_valid",
        ),
        CheckConstraint(
            "expires_at IS NULL OR initiated_by = 'driver'", name="booking_expiry_only_invitations"
        ),
        Index(
            "ix_bookings_pending_expiry",
            "expires_at",
            postgresql_where=text("status = 'pending' AND expires_at IS NOT NULL"),
        ),
        CheckConstraint(
            "route_quality IN ('preliminary', 'road_checked')", name="booking_route_quality_valid"
        ),
        CheckConstraint(
            "(route_quality = 'preliminary' AND detour_minutes IS NULL AND "
            "detour_distance_m IS NULL AND routing_checked_at IS NULL) OR "
            "(route_quality = 'road_checked' AND detour_minutes >= 0 AND "
            "detour_distance_m >= 0 AND routing_checked_at IS NOT NULL)",
            name="booking_route_check_consistent",
        ),
        CheckConstraint("initiated_by IN ('passenger', 'driver')", name="booking_initiator_valid"),
        CheckConstraint(
            "initiated_by = 'passenger' OR passenger_request_id IS NOT NULL",
            name="booking_invitation_has_request",
        ),
        Index(
            "uq_bookings_active_passenger_trip",
            "trip_id",
            "passenger_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'confirmed')"),
        ),
        Index(
            "uq_bookings_one_confirmed_per_request",
            "passenger_request_id",
            unique=True,
            postgresql_where=text("status = 'confirmed'"),
        ),
        Index("ix_bookings_passenger_request_id", "passenger_request_id"),
        Index("ix_bookings_passenger_created", "passenger_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    trip_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("trips.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    passenger_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    pickup: Mapped[object] = mapped_column(
        Geography(geometry_type="POINT", srid=4326, spatial_index=False), nullable=False
    )
    dropoff: Mapped[object] = mapped_column(
        Geography(geometry_type="POINT", srid=4326, spatial_index=False), nullable=False
    )
    requested_seats: Mapped[int] = mapped_column(nullable=False)
    status: Mapped[str] = mapped_column(String(16), default=BookingStatus.PENDING, nullable=False)
    initiated_by: Mapped[str] = mapped_column(
        String(16),
        default=BookingInitiator.PASSENGER,
        server_default=BookingInitiator.PASSENGER.value,
        nullable=False,
    )
    passenger_request_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "passenger_requests.id",
            ondelete="RESTRICT",
            name="bookings_passenger_request_id_fkey",
        ),
        nullable=True,
    )
    route_quality: Mapped[str] = mapped_column(
        String(16), default="preliminary", server_default="preliminary", nullable=False
    )
    detour_minutes: Mapped[float | None] = mapped_column(Float, nullable=True)
    detour_distance_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    routing_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Evening invitations only (ADR 0010): until then the invitation holds its seats;
    # afterwards it expires and the seats are free again.
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
