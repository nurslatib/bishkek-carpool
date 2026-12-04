import uuid
from datetime import UTC, date, datetime, timedelta

from fastapi import HTTPException, status
from geoalchemy2 import Geometry, WKTElement
from sqlalchemy import cast, func, select, update
from sqlalchemy.orm import Session

from app.models.booking import Booking, BookingStatus
from app.models.notification import NotificationKind
from app.models.trip import Trip, TripStatus
from app.models.vehicle import Vehicle
from app.schemas.trip import Point, TripCreateRequest, TripResponse
from app.services.hubs import resolve_hub
from app.services.notifications import notify
from app.services.routing import RoutingProvider, RoutingUnavailable


def point_wkt(point: Point) -> WKTElement:
    return WKTElement(f"POINT({point.longitude} {point.latitude})", srid=4326)


def trip_projection():
    point_geometry = Geometry(geometry_type="POINT", srid=4326)
    return select(
        Trip,
        func.ST_X(cast(Trip.origin, point_geometry)),
        func.ST_Y(cast(Trip.origin, point_geometry)),
        func.ST_X(cast(Trip.destination, point_geometry)),
        func.ST_Y(cast(Trip.destination, point_geometry)),
    )


def serialize_trip(row: tuple) -> TripResponse:
    trip, origin_lon, origin_lat, destination_lon, destination_lat = row
    return TripResponse(
        id=trip.id,
        driver_id=trip.driver_id,
        vehicle_id=trip.vehicle_id,
        origin=Point(longitude=origin_lon, latitude=origin_lat),
        destination=Point(longitude=destination_lon, latitude=destination_lat),
        origin_name=trip.origin_name,
        destination_name=trip.destination_name,
        departure_at=trip.departure_at,
        origin_hub_id=trip.origin_hub_id,
        destination_hub_id=trip.destination_hub_id,
        arrive_by=trip.arrive_by,
        offered_seats=trip.offered_seats,
        max_detour_minutes=trip.max_detour_minutes,
        auto_invite=trip.auto_invite,
        schedule_id=trip.schedule_id,
        status=trip.status,
        created_at=trip.created_at,
    )


def unavailable_router() -> HTTPException:
    return HTTPException(
        status.HTTP_503_SERVICE_UNAVAILABLE, "Road router is unavailable; try again later"
    )


def direct_route(provider: RoutingProvider | None, origin: Point, destination: Point):
    """The road route between a trip's ends; 503 without a router, 422 without a road."""
    if provider is None:
        raise unavailable_router()
    try:
        route = provider.route((origin, destination))
    except RoutingUnavailable as exc:
        raise unavailable_router() from exc
    if route is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "No road route between origin and destination"
        )
    return route


def _departure_for(
    provider: RoutingProvider | None,
    origin: Point,
    destination: Point,
    arrive_by: datetime,
    max_detour_minutes: int,
) -> datetime:
    """Latest departure that still reaches the hub by ``arrive_by`` with a full detour.

    Every later check keeps the combined route within ``max_detour_minutes`` of the
    direct one, so any accepted group of passengers arrives in time (ADR 0008).
    """
    route = direct_route(provider, origin, destination)
    latest = arrive_by - timedelta(seconds=route.duration_s, minutes=max_detour_minutes)
    return latest.replace(second=0, microsecond=0)


def create_trip(
    db: Session,
    driver_id: uuid.UUID,
    data: TripCreateRequest,
    provider: RoutingProvider | None = None,
    *,
    schedule_id: uuid.UUID | None = None,
    schedule_date: date | None = None,
) -> TripResponse:
    now = datetime.now(UTC)
    if data.departure_at is not None and data.departure_at <= now:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Departure must be in the future"
        )
    if data.arrive_by is not None and data.arrive_by <= now:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Arrival is too soon for this route"
        )
    origin_hub = resolve_hub(db, data.origin_hub_id) if data.origin_hub_id else None
    destination_hub = resolve_hub(db, data.destination_hub_id) if data.destination_hub_id else None
    origin = origin_hub.point if origin_hub else data.origin
    destination = destination_hub.point if destination_hub else data.destination
    if origin == destination:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Origin and destination must differ"
        )
    departure_at = data.departure_at
    if data.arrive_by is not None:
        departure_at = _departure_for(
            provider, origin, destination, data.arrive_by, data.max_detour_minutes
        )
        if departure_at <= now:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "Arrival is too soon for this route"
            )
    vehicle = db.scalar(
        select(Vehicle)
        .where(Vehicle.id == data.vehicle_id, Vehicle.owner_id == driver_id)
        .with_for_update()
    )
    if vehicle is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Vehicle not found")
    if data.offered_seats > vehicle.passenger_seats:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Too many offered seats")
    trip = Trip(
        driver_id=driver_id,
        vehicle_id=vehicle.id,
        origin=point_wkt(origin),
        destination=point_wkt(destination),
        origin_name=origin_hub.short_name if origin_hub else data.origin_name,
        destination_name=destination_hub.short_name if destination_hub else data.destination_name,
        departure_at=departure_at,
        origin_hub_id=data.origin_hub_id,
        destination_hub_id=data.destination_hub_id,
        arrive_by=data.arrive_by,
        offered_seats=data.offered_seats,
        max_detour_minutes=data.max_detour_minutes,
        auto_invite=data.auto_invite,
        schedule_id=schedule_id,
        schedule_date=schedule_date,
        status=TripStatus.ACTIVE,
    )
    db.add(trip)
    db.commit()
    return get_trip(db, trip.id, driver_id)


def get_trip(db: Session, trip_id: uuid.UUID, user_id: uuid.UUID) -> TripResponse:
    row = db.execute(
        trip_projection().where(Trip.id == trip_id, Trip.driver_id == user_id)
    ).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Trip not found")
    return serialize_trip(row)


def list_my_trips(db: Session, user_id: uuid.UUID, limit: int, offset: int) -> list[TripResponse]:
    rows = db.execute(
        trip_projection()
        .where(Trip.driver_id == user_id)
        .order_by(Trip.departure_at.desc(), Trip.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return [serialize_trip(row) for row in rows]


def cancel_trip(db: Session, trip_id: uuid.UUID, user_id: uuid.UUID) -> TripResponse:
    trip = db.scalar(
        select(Trip).where(Trip.id == trip_id, Trip.driver_id == user_id).with_for_update()
    )
    if trip is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Trip not found")
    if trip.status != TripStatus.ACTIVE:
        raise HTTPException(status.HTTP_409_CONFLICT, "Trip is not active")
    trip.status = TripStatus.CANCELLED
    cancelled = db.execute(
        update(Booking)
        .where(
            Booking.trip_id == trip.id,
            Booking.status.in_([BookingStatus.PENDING, BookingStatus.CONFIRMED]),
        )
        .values(status=BookingStatus.CANCELLED, updated_at=func.now())
        .returning(Booking.id, Booking.passenger_id),
        execution_options={"synchronize_session": False},
    ).all()
    notify(db, [(id_, passenger, NotificationKind.TRIP_CANCELLED) for id_, passenger in cancelled])
    db.commit()
    return get_trip(db, trip_id, user_id)
