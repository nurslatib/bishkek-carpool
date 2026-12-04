import math
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from geoalchemy2 import Geography
from sqlalchemy import and_, case, cast, func
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.trip import Trip, TripStatus
from app.schemas.trip import Point, TripSearchMatch, TripSearchRequest, TripSearchResponse
from app.services.hubs import resolve_end
from app.services.routing import RoutingProvider, RoutingUnavailable, assess_route, road_route
from app.services.trip_plan import confirmed_seats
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


def search_trips(
    db: Session,
    user_id: uuid.UUID,
    data: TripSearchRequest,
    limit: int,
    offset: int,
    provider: RoutingProvider | None,
) -> TripSearchResponse:
    """Trips a passenger can join, in two time modes (ADR 0008).

    To a hub the passenger names a deadline: only trips to that hub arriving by it,
    and at most ``MATCHING_ARRIVAL_WINDOW_MINUTES`` earlier, qualify. Otherwise the
    driver's departure and the road-checked pickup time must be within the window
    of the desired pickup time; trips leaving the passenger's pickup hub come first.
    """
    now = datetime.now(UTC)
    to_hub = data.arrive_by is not None
    if to_hub and data.arrive_by <= now:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Arrival time must be in the future"
        )
    if not to_hub and data.desired_departure_at <= now:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Desired departure must be in the future"
        )
    pickup_point = resolve_end(db, data.pickup, data.pickup_hub_id)
    dropoff_point = resolve_end(db, data.dropoff, data.dropoff_hub_id)
    if pickup_point == dropoff_point:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Pickup and dropoff must differ")

    settings = get_settings()
    pickup = geography_point(pickup_point)
    dropoff = geography_point(dropoff_point)
    pickup_distance = func.ST_Distance(Trip.origin, pickup)
    dropoff_distance = func.ST_Distance(Trip.destination, dropoff)
    endpoint_compatible = and_(*preliminary_route_conditions(pickup_point, dropoff_point))
    if to_hub:
        time_difference = func.extract("epoch", data.arrive_by - Trip.arrive_by) / 60
        arrival_window = timedelta(minutes=settings.matching_arrival_window_minutes)
        time_conditions = (
            Trip.destination_hub_id == data.dropoff_hub_id,
            Trip.arrive_by <= data.arrive_by,
            Trip.arrive_by >= data.arrive_by - arrival_window,
        )
        ordering = (time_difference,)
    else:
        time_difference = (
            func.abs(func.extract("epoch", Trip.departure_at - data.desired_departure_at)) / 60
        )
        window = timedelta(minutes=settings.matching_time_window_minutes)
        time_conditions = (
            Trip.departure_at <= data.desired_departure_at + window,
            *(
                (Trip.departure_at >= data.desired_departure_at - window,)
                if provider is None
                else ()
            ),
        )
        # Road checks are limited per search; spend them on trips from the same hub first.
        ordering = (
            (case((Trip.origin_hub_id == data.pickup_hub_id, 0), else_=1),)
            if data.pickup_hub_id is not None
            else ()
        ) + (time_difference,)
    rows = list(
        db.execute(
            trip_projection()
            .add_columns(pickup_distance, dropoff_distance, time_difference, endpoint_compatible)
            .where(
                Trip.status == TripStatus.ACTIVE,
                Trip.driver_id != user_id,
                Trip.departure_at > now,
                *time_conditions,
                Trip.offered_seats - confirmed_seats() >= data.requested_seats,
                *((endpoint_compatible,) if provider is None else ()),
            )
            .order_by(*ordering, pickup_distance + dropoff_distance, Trip.id)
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
            departure_difference_minutes=None if to_hub else float(row[7]),
            arrival_difference_minutes=float(row[7]) if to_hub else None,
        )
        if provider is not None and index < settings.routing_max_checks_per_search:
            try:
                assessment = assess_route(
                    provider,
                    match.trip.origin,
                    match.trip.destination,
                    pickup_point,
                    dropoff_point,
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
                    None
                    if to_hub
                    else abs((pickup_eta - data.desired_departure_at).total_seconds()) / 60
                )
            except RoutingUnavailable:
                # Stop calling an unavailable provider for the rest of this request.
                provider = None
            else:
                checked_count += 1
                # To a hub the deadline is what counts: the detour limit keeps it.
                if (
                    pickup_difference is not None
                    and pickup_difference > settings.matching_time_window_minutes
                ):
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
            not row[8]
            or (
                not to_hub
                and match.departure_difference_minutes > settings.matching_time_window_minutes
            )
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
