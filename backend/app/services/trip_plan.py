"""Seats and the combined road route of a trip's accepted passengers.

Shared by bookings (confirmation, invitations), the driver's group proposal and the
passenger search, so that all of them count seats and detours the same way.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from geoalchemy2 import Geometry
from sqlalchemy import cast, func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.booking import Booking, BookingStatus
from app.models.passenger_request import PassengerRequest
from app.models.trip import Trip
from app.schemas.trip import Point, TripResponse
from app.services.group_planning import BookedRide, GroupPlan, fixed_candidate, plan_group
from app.services.routing import RouteMetrics, RoutingProvider, RoutingUnavailable


def confirmed_seats():
    """Correlated subquery: seats already confirmed on the enclosing ``Trip`` row."""
    return (
        select(func.coalesce(func.sum(Booking.requested_seats), 0))
        .where(Booking.trip_id == Trip.id, Booking.status == BookingStatus.CONFIRMED)
        .scalar_subquery()
    )


def taken_seats(db: Session, trip_id: uuid.UUID) -> int:
    return db.scalar(
        select(func.coalesce(func.sum(Booking.requested_seats), 0)).where(
            Booking.trip_id == trip_id, Booking.status == BookingStatus.CONFIRMED
        )
    )


def confirmed_booking_ids(db: Session, trip_id: uuid.UUID) -> set[uuid.UUID]:
    return set(
        db.scalars(
            select(Booking.id).where(
                Booking.trip_id == trip_id, Booking.status == BookingStatus.CONFIRMED
            )
        )
    )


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


def confirmed_rides(db: Session, trip_id: uuid.UUID) -> list[BookedRide]:
    rows = db.execute(
        _rides_query().where(Booking.trip_id == trip_id, Booking.status == BookingStatus.CONFIRMED)
    )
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
