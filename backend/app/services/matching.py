import math
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from geoalchemy2 import Geography
from sqlalchemy import and_, cast, func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.booking import Booking, BookingStatus
from app.models.trip import Trip, TripStatus
from app.schemas.trip import Point, TripSearchMatch, TripSearchRequest, TripSearchResponse
from app.services.routing import RoutingProvider, RoutingUnavailable, assess_route, road_route
from app.services.trips import serialize_trip, trip_projection


def geography_point(point: Point):
    return cast(
        func.ST_SetSRID(func.ST_MakePoint(point.longitude, point.latitude), 4326),
        Geography(geometry_type="POINT", srid=4326),
    )


def preliminary_route_conditions(pickup: Point, dropoff: Point):
    settings = get_settings()
    pickup_geography = geography_point(pickup)
    dropoff_geography = geography_point(dropoff)
    direction_similarity = func.cos(
        func.ST_Azimuth(Trip.origin, Trip.destination)
        - func.ST_Azimuth(pickup_geography, dropoff_geography)
    )
    return (
        func.ST_DWithin(Trip.origin, pickup_geography, settings.matching_pickup_radius_m),
        func.ST_DWithin(Trip.destination, dropoff_geography, settings.matching_dropoff_radius_m),
        direction_similarity
        >= math.cos(math.radians(settings.matching_max_direction_deviation_degrees)),
    )


def confirmed_booking_exists():
    return (
        select(Booking.id)
        .where(Booking.trip_id == Trip.id, Booking.status == BookingStatus.CONFIRMED)
        .exists()
    )


def search_trips(
    db: Session,
    user_id: uuid.UUID,
    data: TripSearchRequest,
    limit: int,
    offset: int,
    provider: RoutingProvider | None,
) -> TripSearchResponse:
    now = datetime.now(UTC)
    if data.desired_departure_at <= now:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Desired departure must be in the future"
        )

    settings = get_settings()
    pickup = geography_point(data.pickup)
    dropoff = geography_point(data.dropoff)
    pickup_distance = func.ST_Distance(Trip.origin, pickup)
    dropoff_distance = func.ST_Distance(Trip.destination, dropoff)
    departure_difference = (
        func.abs(func.extract("epoch", Trip.departure_at - data.desired_departure_at)) / 60
    )
    endpoint_compatible = and_(*preliminary_route_conditions(data.pickup, data.dropoff))
    window = timedelta(minutes=settings.matching_time_window_minutes)
    rows = list(
        db.execute(
            trip_projection()
            .add_columns(
                pickup_distance, dropoff_distance, departure_difference, endpoint_compatible
            )
            .where(
                Trip.status == TripStatus.ACTIVE,
                Trip.driver_id != user_id,
                Trip.departure_at > now,
                Trip.departure_at <= data.desired_departure_at + window,
                *(
                    (Trip.departure_at >= data.desired_departure_at - window,)
                    if provider is None
                    else ()
                ),
                Trip.offered_seats >= data.requested_seats,
                *((endpoint_compatible,) if provider is None else ()),
                ~confirmed_booking_exists(),
            )
            .order_by(departure_difference, pickup_distance + dropoff_distance, Trip.id)
            .limit(limit)
            .offset(offset)
        )
    )
    items = []
    checked_count = 0
    for index, row in enumerate(rows):
        match = TripSearchMatch(
            trip=serialize_trip(row[:5]),
            pickup_distance_m=row[5],
            dropoff_distance_m=row[6],
            departure_difference_minutes=float(row[7]),
        )
        if provider is not None and index < settings.routing_max_checks_per_search:
            try:
                assessment = assess_route(
                    provider,
                    match.trip.origin,
                    match.trip.destination,
                    data.pickup,
                    data.dropoff,
                    match.trip.max_detour_minutes,
                )
                if not assessment.compatible:
                    checked_count += 1
                    continue
                if assessment.baseline is None or assessment.via is None:
                    raise RoutingUnavailable
                driver_route = road_route(assessment.baseline)
                shared_route = road_route(assessment.via)
                pickup_eta = match.trip.departure_at + timedelta(
                    seconds=assessment.via.legs[0].duration_s
                )
                pickup_difference = (
                    abs((pickup_eta - data.desired_departure_at).total_seconds()) / 60
                )
            except RoutingUnavailable:
                # Stop calling an unavailable provider for the rest of this request.
                provider = None
            else:
                checked_count += 1
                if pickup_difference > settings.matching_time_window_minutes:
                    continue
                match.quality = "road_checked"
                match.routing_checked = True
                match.detour_minutes = assessment.detour_minutes
                match.detour_distance_m = assessment.detour_distance_m
                match.pickup_eta_at = pickup_eta
                match.pickup_time_difference_minutes = pickup_difference
                match.driver_route = driver_route
                match.shared_route = shared_route
        if match.quality == "preliminary" and (
            not row[8] or match.departure_difference_minutes > settings.matching_time_window_minutes
        ):
            continue
        items.append(match)
    if rows and checked_count == len(rows):
        quality = "road_checked"
    elif checked_count:
        quality = "mixed"
    else:
        quality = "preliminary"
    return TripSearchResponse(
        quality=quality,
        routing_checked=quality == "road_checked",
        items=items,
        limit=limit,
        offset=offset,
    )
