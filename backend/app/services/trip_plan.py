"""Seats and the combined road route of a trip's accepted passengers.

Shared by bookings (confirmation, invitations), the driver's group proposal, the
evening run and the passenger search, so that all of them count seats and detours
the same way.

A booking *holds* its seats when it is confirmed, or when it is an evening
invitation that has not expired yet (ADR 0010): such a passenger may still accept,
so the seats and their stops are kept for them.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from geoalchemy2 import Geometry
from sqlalchemy import and_, cast, func, or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.booking import Booking, BookingStatus
from app.models.passenger_request import PassengerRequest
from app.models.trip import Trip
from app.schemas.trip import Point, TripResponse
from app.services.group_planning import BookedRide, GroupPlan, fixed_candidate, plan_group
from app.services.routing import RouteMetrics, RoutingProvider, RoutingUnavailable


def holds_seats():
    """Condition on ``Booking``: confirmed, or an evening invitation not yet expired."""
    return or_(
        Booking.status == BookingStatus.CONFIRMED,
        and_(Booking.status == BookingStatus.PENDING, Booking.expires_at > func.now()),
    )


def held_seats():
    """Correlated subquery: seats held on the enclosing ``Trip`` row."""
    return (
        select(func.coalesce(func.sum(Booking.requested_seats), 0))
        .where(Booking.trip_id == Trip.id, holds_seats())
        .scalar_subquery()
    )


def _held(trip_id: uuid.UUID, excluding: uuid.UUID | None):
    conditions = [Booking.trip_id == trip_id, holds_seats()]
    if excluding is not None:
        conditions.append(Booking.id != excluding)
    return conditions


def taken_seats(db: Session, trip_id: uuid.UUID, excluding: uuid.UUID | None = None) -> int:
    return db.scalar(
        select(func.coalesce(func.sum(Booking.requested_seats), 0)).where(
            *_held(trip_id, excluding)
        )
    )


def held_booking_ids(
    db: Session, trip_id: uuid.UUID, excluding: uuid.UUID | None = None
) -> set[uuid.UUID]:
    return set(db.scalars(select(Booking.id).where(*_held(trip_id, excluding))))


def _rides_query():
    point_geometry = Geometry(geometry_type="POINT", srid=4326)
    return (
        select(
            Booking.id,
            func.ST_X(cast(Booking.pickup, point_geometry)),
            func.ST_Y(cast(Booking.pickup, point_geometry)),
            func.ST_X(cast(Booking.dropoff, point_geometry)),
            func.ST_Y(cast(Booking.dropoff, point_geometry)),
            Booking.requested_seats,
            PassengerRequest.desired_departure_at,
        )
        .outerjoin(PassengerRequest, Booking.passenger_request_id == PassengerRequest.id)
        .order_by(Booking.created_at, Booking.id)
    )


def _ride(row: tuple) -> BookedRide:
    booking_id, pickup_lon, pickup_lat, dropoff_lon, dropoff_lat, seats, desired = row
    return BookedRide(
        id=booking_id,
        pickup=Point(longitude=pickup_lon, latitude=pickup_lat),
        dropoff=Point(longitude=dropoff_lon, latitude=dropoff_lat),
        requested_seats=seats,
        desired_departure_at=desired,
    )


def held_rides(db: Session, trip_id: uuid.UUID) -> list[BookedRide]:
    """Passengers the trip's route must keep: confirmed ones and live evening invitations."""
    rows = db.execute(_rides_query().where(*_held(trip_id, None)))
    return [_ride(row) for row in rows]


def booking_ride(db: Session, booking_id: uuid.UUID) -> BookedRide:
    return _ride(db.execute(_rides_query().where(Booking.id == booking_id)).one())


@dataclass(frozen=True)
class CombinedRoute:
    baseline: RouteMetrics
    plan: GroupPlan

    @property
    def detour_minutes(self) -> float:
        return max(0.0, (self.plan.route.duration_s - self.baseline.duration_s) / 60)

    @property
    def detour_distance_m(self) -> float:
        return max(0.0, self.plan.route.distance_m - self.baseline.distance_m)


def route_with_rides(
    trip: TripResponse, rides: Sequence[BookedRide], provider: RoutingProvider
) -> CombinedRoute | None:
    """Route the driver through every given passenger within the trip's limits.

    Returns ``None`` when no such route was found: the detour, the extra distance,
    a pickup time window or the seats per segment would be exceeded. The search is
    the bounded greedy insertion of ``plan_group``, not an exhaustive one.
    Raises ``RoutingUnavailable`` when the router gives no trustworthy answer.
    """
    settings = get_settings()
    baseline = provider.route((trip.origin, trip.destination))
    if baseline is None:
        return None
    if len(baseline.legs) != 1:
        raise RoutingUnavailable
    plan = plan_group(
        trip,
        baseline,
        [],
        provider,
        settings.matching_max_extra_distance_m,
        settings.matching_time_window_minutes,
        fixed=[fixed_candidate(ride) for ride in rides],
    )
    return CombinedRoute(baseline, plan) if plan.fixed_ok else None
