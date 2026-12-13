"""The evening batch matching of the next day's rides (ADR 0010).

At ``EVENING_MATCH_TIME`` (20:00 Asia/Bishkek) the run creates tomorrow's rides of
all schedules and then matches every active trip of tomorrow, one-off trips
included, against tomorrow's passenger requests. Trips go in order of departure;
each is planned exactly like the driver's own proposal (``plan_passengers``), but
only with the seats still free and only with passengers who have neither a booking
nor an invitation around that time. Where the driver allows it (``auto_invite``),
the run invites the planned passengers on the driver's behalf; such an invitation
holds its seats for ``EVENING_INVITATION_MINUTES`` and then expires. Every driver
gets a summary of their trip with a button to cancel it.

Each trip is handled in one transaction under its row lock and recorded in
``evening_results``, so a repeated or concurrent run skips it. Rides created
after the run, and requests left without a match, are matched the ordinary way.
"""

import logging
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.booking import Booking, BookingInitiator, BookingStatus
from app.models.evening import EveningResult, EveningRun
from app.models.notification import NotificationKind
from app.models.passenger_request import PassengerRequest, PassengerRequestStatus
from app.models.trip import Trip, TripStatus
from app.services.notifications import notify, notify_trip
from app.services.passenger_requests import (
    PassengerPlan,
    new_rides,
    not_busy,
    plan_passengers,
    request_moment,
)
from app.services.routing import RoutingProvider, get_routing_provider, get_walking_provider
from app.services.schedules import create_rides, due_days, evening_of, local_date, local_moment
from app.services.trip_plan import held_booking_ids
from app.services.trips import fill_routes, point_wkt, serialize_trip, trip_projection

logger = logging.getLogger(__name__)

# An unfinished run older than this is taken over by the next attempt.
STALE_RUN = timedelta(minutes=15)
# Without a router nothing can be planned: such trips wait for the next attempt.
RETRY_REASONS = {"router_unavailable", "walking_router_unavailable"}
CANDIDATES = 12

Outcome = Literal["done", "skipped", "deferred"]


@dataclass(frozen=True)
class EveningReport:
    run_date: date
    ran: bool
    trips: int = 0
    invitations: int = 0
    deferred: int = 0


def evening_due(now: datetime) -> date | None:
    """The day the evening run is for at ``now``: tomorrow once the evening has come."""
    tomorrow = local_date(now) + timedelta(days=1)
    return tomorrow if evening_of(tomorrow) <= now else None


def _claim(db: Session, run_date: date, now: datetime, force: bool) -> bool:
    inserted = db.scalar(
        insert(EveningRun)
        .values(run_date=run_date, started_at=now)
        .on_conflict_do_nothing()
        .returning(EveningRun.run_date)
    )
    if inserted is not None:
        db.commit()
        return True
    run = db.scalar(select(EveningRun).where(EveningRun.run_date == run_date).with_for_update())
    if not force and (run.finished_at is not None or run.started_at > now - STALE_RUN):
        db.rollback()
        return False
    run.started_at = now
    run.finished_at = None
    db.commit()
    return True


def _still_free(db: Session, request_id: uuid.UUID, now: datetime) -> bool:
    """Re-checks the request under its lock: still open and its passenger not busy."""
    request = db.scalar(
        select(PassengerRequest).where(PassengerRequest.id == request_id).with_for_update(read=True)
    )
    if request.status != PassengerRequestStatus.ACTIVE or request_moment(request) <= now:
        return False
    return (
        db.scalar(select(PassengerRequest.id).where(PassengerRequest.id == request_id, *not_busy()))
        is not None
    )


def _plan(
    db: Session,
    trip_id: uuid.UUID,
    provider: RoutingProvider | None,
    walking_provider: RoutingProvider | None,
    now: datetime,
) -> tuple[Outcome | None, Trip | None, PassengerPlan | None]:
    """Plan the trip, then lock it; the plan must still match its passengers holding seats."""
    for _ in range(2):
        trip = serialize_trip(db.execute(trip_projection().where(Trip.id == trip_id)).one())
        result = plan_passengers(db, trip, provider, walking_provider, CANDIDATES, 0, evening=True)
        if result.reason in RETRY_REASONS:
            db.rollback()
            return "deferred", None, None
        # Lock order everywhere: trip, then passenger request, then bookings.
        locked = db.scalar(select(Trip).where(Trip.id == trip_id).with_for_update())
        done = db.scalar(select(EveningResult.trip_id).where(EveningResult.trip_id == trip_id))
        if locked.status != TripStatus.ACTIVE or locked.departure_at <= now or done is not None:
            db.rollback()
            return "skipped", None, None
        if result.plan is None or held_booking_ids(db, trip_id) == {r.id for r in result.held}:
            return None, locked, result
        # Someone booked or cancelled meanwhile: plan again.
        db.rollback()
    return "deferred", None, None


def _match_trip(
    db: Session,
    trip_id: uuid.UUID,
    run_date: date,
    provider: RoutingProvider | None,
    walking_provider: RoutingProvider | None,
    now: datetime,
    expires_at: datetime,
) -> Outcome:
    outcome, trip, result = _plan(db, trip_id, provider, walking_provider, now)
    if outcome is not None:
        return outcome
    rides = new_rides(result) if result.reason is None else []
    invited: list[Booking] = []
    if trip.auto_invite and rides:
        plan, baseline = result.plan, result.baseline
        for ride in rides:
            request = ride.candidate.request
            if not _still_free(db, request.id, now):
                continue
            booking = Booking(
                trip_id=trip.id,
                passenger_id=request.passenger_id,
                passenger_request_id=request.id,
                initiated_by=BookingInitiator.DRIVER,
                pickup=point_wkt(ride.pickup.point),
                dropoff=point_wkt(ride.dropoff.point),
                requested_seats=request.requested_seats,
                status=BookingStatus.PENDING,
                # As for a driver's invitation: the detour of the whole planned route.
                route_quality="road_checked",
                detour_minutes=max(0.0, (plan.route.duration_s - baseline.duration_s) / 60),
                detour_distance_m=max(0.0, plan.route.distance_m - baseline.distance_m),
                routing_checked_at=now,
                expires_at=min(expires_at, trip.departure_at),
            )
            db.add(booking)
            # Visible to the next passenger's busy check (one passenger, two requests).
            db.flush()
            invited.append(booking)
    db.add(
        EveningResult(
            trip_id=trip.id,
            run_date=run_date,
            auto_invite=trip.auto_invite,
            proposed=len(rides),
            invited=len(invited),
            reason=result.reason,
        )
    )
    notify(db, [(b.id, b.passenger_id, NotificationKind.INVITATION_RECEIVED) for b in invited])
    notify_trip(db, [(trip.id, trip.driver_id, NotificationKind.EVENING_SUMMARY)])
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return "deferred"
    return "done"


def run_evening(
    db: Session,
    run_date: date,
    provider: RoutingProvider | None,
    walking_provider: RoutingProvider | None,
    *,
    now: datetime | None = None,
    force: bool = False,
) -> EveningReport:
    """Match the rides of ``run_date``; a no-op if that run is done or in progress.

    ``force`` runs again even after a finished run: only trips not yet handled are
    matched, e.g. ones created after the evening.
    """
    now = now or datetime.now(UTC)
    if not _claim(db, run_date, now, force):
        return EveningReport(run_date, ran=False)
    create_rides(db, [run_date], now, provider)
    start = max(now, local_moment(run_date, time(0)))
    end = local_moment(run_date + timedelta(days=1), time(0))
    trip_ids = db.scalars(
        select(Trip.id)
        .where(
            Trip.status == TripStatus.ACTIVE,
            Trip.departure_at > start,
            Trip.departure_at < end,
            ~select(EveningResult.trip_id).where(EveningResult.trip_id == Trip.id).exists(),
        )
        .order_by(Trip.departure_at, Trip.id)
    ).all()
    db.rollback()
    expires_at = now + timedelta(minutes=get_settings().evening_invitation_minutes)
    deferred = 0
    for trip_id in trip_ids:
        try:
            outcome = _match_trip(
                db, trip_id, run_date, provider, walking_provider, now, expires_at
            )
        except Exception:
            db.rollback()
            logger.exception("Evening run for %s: trip %s failed", run_date, trip_id)
            outcome = "deferred"
        if outcome == "deferred":
            deferred += 1
    trips, invitations = db.execute(
        select(func.count(), func.coalesce(func.sum(EveningResult.invited), 0)).where(
            EveningResult.run_date == run_date
        )
    ).one()
    run = db.scalar(select(EveningRun).where(EveningRun.run_date == run_date).with_for_update())
    run.trips = trips
    run.invitations = invitations
    # Deferred trips keep the run open; the next attempt after STALE_RUN handles them.
    run.finished_at = None if deferred else datetime.now(UTC)
    db.commit()
    return EveningReport(run_date, True, trips, invitations, deferred)


def expire_invitations(db: Session, now: datetime | None = None) -> int:
    """Expire evening invitations nobody accepted in time; their seats are free again.

    Rows another transaction is changing are skipped and expire on the next call.
    """
    now = now or datetime.now(UTC)
    ids = db.scalars(
        select(Booking.id)
        .where(Booking.status == BookingStatus.PENDING, Booking.expires_at <= now)
        .limit(500)
        .with_for_update(skip_locked=True)
    ).all()
    if ids:
        db.execute(
            update(Booking)
            .where(Booking.id.in_(ids))
            .values(status=BookingStatus.EXPIRED, updated_at=func.now()),
            execution_options={"synchronize_session": False},
        )
    db.commit()
    return len(ids)


class EveningScheduler:
    """Background thread of the API process: expires invitations, stores the road
    routes trips were created without (ADR 0011) and starts the evening run once the
    evening has come (Asia/Bishkek time).

    On start it also creates the rides of days whose evening passed while the
    service was down. Several API processes may run it: the run row and the trip
    locks keep them from doing the same work twice.
    """

    def __init__(self, session_factory: Callable[[], Session], interval: float) -> None:
        self._session_factory = session_factory
        self._interval = interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="scheduler", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=self._interval + 60)

    def _run(self) -> None:
        try:
            now = datetime.now(UTC)
            with self._session_factory() as db:
                create_rides(db, due_days(now), now, get_routing_provider())
        except Exception:
            logger.exception("Creating today's scheduled rides failed")
        while not self._stop.is_set():
            try:
                self.tick(datetime.now(UTC))
            except Exception:
                logger.exception("Scheduler tick failed")
            self._stop.wait(self._interval)

    def tick(self, now: datetime) -> None:
        with self._session_factory() as db:
            expire_invitations(db, now)
        with self._session_factory() as db:
            fill_routes(db, get_routing_provider())
        run_date = evening_due(now)
        if run_date is None:
            return
        with self._session_factory() as db:
            run = db.get(EveningRun, run_date)
            if run is not None and run.finished_at is not None:
                return
            report = run_evening(
                db, run_date, get_routing_provider(), get_walking_provider(), now=now
            )
        if report.ran:
            logger.info(
                "Evening run for %s: %d trips, %d invitations, %d deferred",
                report.run_date,
                report.trips,
                report.invitations,
                report.deferred,
            )
