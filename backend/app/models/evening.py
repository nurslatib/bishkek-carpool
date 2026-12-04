import uuid
from datetime import date, datetime

from sqlalchemy import Boolean, CheckConstraint, Date, DateTime, ForeignKey, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class EveningRun(Base):
    """One evening batch matching of the next day's rides (ADR 0010).

    The row is claimed before the run and marked finished after it; a run left
    unfinished is taken over by the next attempt. Trips already in
    ``evening_results`` are skipped, so a repeated run only handles the rest.
    """

    __tablename__ = "evening_runs"

    # The date whose rides were matched, i.e. the day after the evening.
    run_date: Mapped[date] = mapped_column(Date, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    trips: Mapped[int] = mapped_column(default=0, server_default="0", nullable=False)
    invitations: Mapped[int] = mapped_column(default=0, server_default="0", nullable=False)


class EveningResult(Base):
    """What the evening run found for one trip; the driver's summary is built from it.

    ``proposed`` passengers fit the trip; with ``auto_invite`` the run invited
    ``invited`` of them on the driver's behalf. ``reason`` explains an empty result
    that is not simply a lack of passengers.
    """

    __tablename__ = "evening_results"
    __table_args__ = (
        CheckConstraint(
            "proposed >= 0 AND invited BETWEEN 0 AND proposed", name="evening_result_counts_valid"
        ),
    )

    trip_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("trips.id", ondelete="RESTRICT"), primary_key=True
    )
    run_date: Mapped[date] = mapped_column(
        Date, ForeignKey("evening_runs.run_date", ondelete="RESTRICT"), index=True, nullable=False
    )
    auto_invite: Mapped[bool] = mapped_column(Boolean, nullable=False)
    proposed: Mapped[int] = mapped_column(nullable=False)
    invited: Mapped[int] = mapped_column(nullable=False)
    reason: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
