import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class NotificationKind(StrEnum):
    BOOKING_REQUESTED = "booking_requested"  # to the driver
    INVITATION_RECEIVED = "invitation_received"  # to the passenger
    BOOKING_CONFIRMED = "booking_confirmed"  # to the passenger
    INVITATION_ACCEPTED = "invitation_accepted"  # to the driver
    BOOKING_REJECTED = "booking_rejected"  # to the passenger
    INVITATION_DECLINED = "invitation_declined"  # to the driver
    CANCELLED_BY_DRIVER = "cancelled_by_driver"  # to the passenger
    CANCELLED_BY_PASSENGER = "cancelled_by_passenger"  # to the driver
    TRIP_CANCELLED = "trip_cancelled"  # to the passenger
    # About a trip rather than a booking (ADR 0010).
    EVENING_SUMMARY = "evening_summary"  # to the driver


class NotificationStatus(StrEnum):
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"


class Notification(Base):
    """A bot message waiting to be sent (ADR 0007).

    Written in the transaction that changes the booking (or, for the evening summary,
    in the run's transaction for the trip). It stores no text: the message is built
    from the booking or trip when it is sent, so names and places are not copied here.
    """

    __tablename__ = "notifications"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'sent', 'failed')", name="notification_status_valid"
        ),
        CheckConstraint("attempts >= 0", name="notification_attempts_valid"),
        # A message is about one booking or, for the evening summary, one trip.
        CheckConstraint(
            "(booking_id IS NULL) <> (trip_id IS NULL)", name="notification_one_subject"
        ),
        Index(
            "ix_notifications_due",
            "next_attempt_at",
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    booking_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("bookings.id", ondelete="RESTRICT")
    )
    trip_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("trips.id", ondelete="RESTRICT", name="notifications_trip_id_fkey"),
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), default=NotificationStatus.PENDING, nullable=False
    )
    attempts: Mapped[int] = mapped_column(default=0, nullable=False)
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
