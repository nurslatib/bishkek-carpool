import uuid
from datetime import datetime
from enum import StrEnum

from geoalchemy2 import Geography
from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, func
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
    desired_departure_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    requested_seats: Mapped[int] = mapped_column(nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), default=PassengerRequestStatus.ACTIVE, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
