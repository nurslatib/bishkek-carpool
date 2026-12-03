import uuid
from datetime import UTC, datetime

from fastapi import HTTPException, status
from geoalchemy2 import Geometry, WKTElement
from sqlalchemy import cast, func, select, update
from sqlalchemy.orm import Session

from app.models.booking import Booking, BookingStatus
from app.models.notification import NotificationKind
from app.models.trip import Trip, TripStatus
from app.models.vehicle import Vehicle
from app.schemas.trip import Point, TripCreateRequest, TripResponse
from app.services.notifications import notify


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
        offered_seats=trip.offered_seats,
        max_detour_minutes=trip.max_detour_minutes,
        status=trip.status,
        created_at=trip.created_at,
    )


def create_trip(db: Session, driver_id: uuid.UUID, data: TripCreateRequest) -> TripResponse:
    if data.departure_at <= datetime.now(UTC):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Departure must be in the future"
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
        origin=point_wkt(data.origin),
        destination=point_wkt(data.destination),
        origin_name=data.origin_name,
        destination_name=data.destination_name,
        departure_at=data.departure_at,
        offered_seats=data.offered_seats,
        max_detour_minutes=data.max_detour_minutes,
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
