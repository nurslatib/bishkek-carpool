import uuid
from datetime import date, datetime
from enum import StrEnum

from geoalchemy2 import Geography
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class TripStatus(StrEnum):
    ACTIVE = "active"
    CANCELLED = "cancelled"
    COMPLETED = "completed"


class Trip(Base):
    __tablename__ = "trips"
    __table_args__ = (
        CheckConstraint("offered_seats BETWEEN 1 AND 8", name="trip_seats_1_8"),
        CheckConstraint("max_detour_minutes BETWEEN 0 AND 120", name="trip_detour_0_120"),
        CheckConstraint("status IN ('active', 'cancelled', 'completed')", name="trip_status_valid"),
        Index("ix_trips_status_departure", "status", "departure_at"),
        Index("ix_trips_origin_gist", "origin", postgresql_using="gist"),
        Index("ix_trips_destination_gist", "destination", postgresql_using="gist"),
        # A trip to a hub is planned by the time it must arrive there (ADR 0008).
        CheckConstraint(
            "(arrive_by IS NULL) = (destination_hub_id IS NULL)", name="trip_arrive_by_iff_hub"
        ),
        CheckConstraint(
            "arrive_by IS NULL OR arrive_by >= departure_at", name="trip_arrives_after_departure"
        ),
        Index("ix_trips_destination_hub_arrival", "destination_hub_id", "arrive_by"),
        Index("ix_trips_origin_hub_departure", "origin_hub_id", "departure_at"),
        # One trip per schedule and date (ADR 0010).
        UniqueConstraint("schedule_id", "schedule_date", name="uq_trips_schedule_date"),
        CheckConstraint(
            "schedule_id IS NULL OR schedule_date IS NOT NULL", name="trips_schedule_has_date"
        ),
        # The driver's own road route, an index for matching (ADR 0011).
        CheckConstraint(
            "(route IS NULL) = (route_distance_m IS NULL)"
            " AND (route IS NULL) = (route_duration_s IS NULL)"
            " AND (route IS NULL) = (route_checked_at IS NULL)",
            name="trip_route_complete",
        ),
        CheckConstraint(
            "route_distance_m IS NULL OR (route_distance_m >= 0 AND route_duration_s >= 0)",
            name="trip_route_metrics_valid",
        ),
        Index("ix_trips_route_gist", "route", postgresql_using="gist"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    driver_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    vehicle_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("vehicles.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    origin: Mapped[object] = mapped_column(
        Geography(geometry_type="POINT", srid=4326, spatial_index=False), nullable=False
    )
    destination: Mapped[object] = mapped_column(
        Geography(geometry_type="POINT", srid=4326, spatial_index=False), nullable=False
    )
    origin_name: Mapped[str] = mapped_column(String(120), nullable=False)
    destination_name: Mapped[str] = mapped_column(String(120), nullable=False)
    departure_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    origin_hub_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("hubs.id", ondelete="RESTRICT")
    )
    destination_hub_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("hubs.id", ondelete="RESTRICT")
    )
    # Deadline at the destination hub; departure_at is derived from it on creation.
    arrive_by: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    offered_seats: Mapped[int] = mapped_column(nullable=False)
    max_detour_minutes: Mapped[int] = mapped_column(nullable=False)
    status: Mapped[str] = mapped_column(String(16), default=TripStatus.ACTIVE, nullable=False)
    # The evening run may invite matching passengers on the driver's behalf (ADR 0010).
    auto_invite: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true", nullable=False
    )
    # The regular trip this one was created from, and for which date.
    schedule_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("trip_schedules.id", ondelete="SET NULL", name="trips_schedule_id_fkey"),
    )
    schedule_date: Mapped[date | None] = mapped_column(Date)
    # Origin to destination without passengers; empty until a router has answered.
    route: Mapped[object | None] = mapped_column(
        Geography(geometry_type="LINESTRING", srid=4326, spatial_index=False)
    )
    route_distance_m: Mapped[float | None] = mapped_column(Float)
    route_duration_s: Mapped[float | None] = mapped_column(Float)
    route_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
