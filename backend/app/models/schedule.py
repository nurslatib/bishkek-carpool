import uuid
from datetime import date, datetime, time
from enum import StrEnum

from geoalchemy2 import Geography
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    SmallInteger,
    String,
    Time,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

WEEKDAYS_VALID = (
    "cardinality(weekdays) BETWEEN 1 AND 7 AND weekdays <@ ARRAY[1, 2, 3, 4, 5, 6, 7]::smallint[]"
)


class ScheduleStatus(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"


def _point() -> Mapped[object]:
    return mapped_column(
        Geography(geometry_type="POINT", srid=4326, spatial_index=False), nullable=False
    )


def _hub() -> Mapped[uuid.UUID | None]:
    return mapped_column(UUID(as_uuid=True), ForeignKey("hubs.id", ondelete="RESTRICT"))


class _Recurrence:
    """When a schedule repeats (ADR 0010).

    ``weekdays`` are ISO numbers, Monday = 1. ``local_time`` is a wall-clock time in
    Asia/Bishkek, the only user zone: each day's ride gets a timezone-aware moment
    when it is created. Rides are created up to and including ``valid_until``.
    """

    weekdays: Mapped[list[int]] = mapped_column(ARRAY(SmallInteger), nullable=False)
    local_time: Mapped[time] = mapped_column(Time, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), default=ScheduleStatus.ACTIVE, server_default="active", nullable=False
    )
    valid_until: Mapped[date | None] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class TripSchedule(_Recurrence, Base):
    """A driver's regular trip in one direction.

    ``local_time`` is the departure, or the arrival deadline when the destination is
    a hub (ADR 0008). ``auto_invite`` lets the evening run invite matching passengers
    on the driver's behalf; each day's trip copies it.
    """

    __tablename__ = "trip_schedules"
    __table_args__ = (
        CheckConstraint("offered_seats BETWEEN 1 AND 8", name="trip_schedule_seats_1_8"),
        CheckConstraint("max_detour_minutes BETWEEN 0 AND 120", name="trip_schedule_detour_0_120"),
        CheckConstraint("status IN ('active', 'paused')", name="trip_schedule_status_valid"),
        CheckConstraint(WEEKDAYS_VALID, name="trip_schedule_weekdays_valid"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    driver_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    vehicle_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("vehicles.id", ondelete="RESTRICT"), nullable=False
    )
    origin: Mapped[object] = _point()
    destination: Mapped[object] = _point()
    origin_name: Mapped[str] = mapped_column(String(120), nullable=False)
    destination_name: Mapped[str] = mapped_column(String(120), nullable=False)
    origin_hub_id: Mapped[uuid.UUID | None] = _hub()
    destination_hub_id: Mapped[uuid.UUID | None] = _hub()
    offered_seats: Mapped[int] = mapped_column(nullable=False)
    max_detour_minutes: Mapped[int] = mapped_column(nullable=False)
    auto_invite: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true", nullable=False
    )


class RideSchedule(_Recurrence, Base):
    """A passenger's regular ride in one direction.

    ``local_time`` is the desired pickup time, or the arrival deadline when the
    dropoff is a hub (ADR 0008).
    """

    __tablename__ = "ride_schedules"
    __table_args__ = (
        CheckConstraint("requested_seats BETWEEN 1 AND 8", name="ride_schedule_seats_1_8"),
        CheckConstraint("max_walk_minutes IN (0, 3, 5)", name="ride_schedule_walk_minutes_valid"),
        CheckConstraint("status IN ('active', 'paused')", name="ride_schedule_status_valid"),
        CheckConstraint(WEEKDAYS_VALID, name="ride_schedule_weekdays_valid"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    passenger_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    pickup: Mapped[object] = _point()
    dropoff: Mapped[object] = _point()
    pickup_hub_id: Mapped[uuid.UUID | None] = _hub()
    dropoff_hub_id: Mapped[uuid.UUID | None] = _hub()
    requested_seats: Mapped[int] = mapped_column(nullable=False)
    max_walk_minutes: Mapped[int] = mapped_column(
        SmallInteger, default=5, server_default="5", nullable=False
    )
