import uuid
from datetime import date, datetime
from enum import StrEnum

from geoalchemy2 import Geography
from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class PassengerRequestStatus(StrEnum):
    ACTIVE = "active"
    CANCELLED = "cancelled"


class PassengerRequest(Base):
    __tablename__ = "passenger_requests"
    __table_args__ = (
        CheckConstraint("requested_seats BETWEEN 1 AND 8", name="passenger_request_seats_1_8"),
        CheckConstraint("status IN ('active', 'cancelled')", name="passenger_request_status_valid"),
        Index("ix_passenger_requests_status_time", "status", "desired_departure_at"),
        Index("ix_passenger_requests_pickup_gist", "pickup", postgresql_using="gist"),
        Index("ix_passenger_requests_dropoff_gist", "dropoff", postgresql_using="gist"),
        # To a hub the passenger names an arrival deadline, elsewhere a pickup time.
        CheckConstraint(
            "(desired_departure_at IS NULL) <> (arrive_by IS NULL)",
            name="passenger_request_one_time",
        ),
        CheckConstraint(
            "(arrive_by IS NULL) = (dropoff_hub_id IS NULL)",
            name="passenger_request_arrive_by_iff_hub",
        ),
        Index("ix_passenger_requests_dropoff_hub_arrival", "dropoff_hub_id", "arrive_by"),
        CheckConstraint(
            "max_walk_minutes IN (0, 3, 5)", name="passenger_request_walk_minutes_valid"
        ),
        # One request per schedule and date (ADR 0010).
        UniqueConstraint(
            "schedule_id", "schedule_date", name="uq_passenger_requests_schedule_date"
        ),
        CheckConstraint(
            "schedule_id IS NULL OR schedule_date IS NOT NULL",
            name="passenger_requests_schedule_has_date",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    passenger_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    pickup: Mapped[object] = mapped_column(
        Geography(geometry_type="POINT", srid=4326, spatial_index=False), nullable=False
    )
    dropoff: Mapped[object] = mapped_column(
        Geography(geometry_type="POINT", srid=4326, spatial_index=False), nullable=False
    )
    desired_departure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pickup_hub_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("hubs.id", ondelete="RESTRICT")
    )
    dropoff_hub_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("hubs.id", ondelete="RESTRICT")
    )
    arrive_by: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    requested_seats: Mapped[int] = mapped_column(nullable=False)
    # How long the rider walks at most to a pickup on, or from a dropoff on, the
    # driver's route (ADR 0009); 0 means door to door only.
    max_walk_minutes: Mapped[int] = mapped_column(
        SmallInteger, server_default="5", default=5, nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(16), default=PassengerRequestStatus.ACTIVE, nullable=False
    )
    # The regular ride this request was created from, and for which date.
    schedule_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "ride_schedules.id", ondelete="SET NULL", name="passenger_requests_schedule_id_fkey"
        ),
    )
    schedule_date: Mapped[date | None] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
