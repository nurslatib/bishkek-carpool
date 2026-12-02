import uuid
from datetime import UTC, datetime

from fastapi import HTTPException, status
from geoalchemy2 import Geometry
from sqlalchemy import cast, func, or_, select
from sqlalchemy.orm import Session

from app.models.booking import Booking, BookingStatus
from app.models.trip import Trip, TripStatus
from app.schemas.booking import BookingCreateRequest, BookingResponse
from app.schemas.trip import Point
from app.services.matching import confirmed_booking_exists, preliminary_route_conditions
from app.services.routing import RoutingProvider, RoutingUnavailable, assess_route, road_route
from app.services.trips import point_wkt, serialize_trip, trip_projection


def booking_projection():
    point_geometry = Geometry(geometry_type="POINT", srid=4326)
    return select(
        Booking,
        func.ST_X(cast(Booking.pickup, point_geometry)),
        func.ST_Y(cast(Booking.pickup, point_geometry)),
        func.ST_X(cast(Booking.dropoff, point_geometry)),
        func.ST_Y(cast(Booking.dropoff, point_geometry)),
    )


def serialize_booking(row: tuple) -> BookingResponse:
    booking, pickup_lon, pickup_lat, dropoff_lon, dropoff_lat = row
    return BookingResponse(
        id=booking.id,
        trip_id=booking.trip_id,
        passenger_id=booking.passenger_id,
        pickup=Point(longitude=pickup_lon, latitude=pickup_lat),
        dropoff=Point(longitude=dropoff_lon, latitude=dropoff_lat),
        requested_seats=booking.requested_seats,
        status=booking.status,
        route_quality=booking.route_quality,
        detour_minutes=booking.detour_minutes,
        detour_distance_m=booking.detour_distance_m,
        routing_checked_at=booking.routing_checked_at,
        created_at=booking.created_at,
        updated_at=booking.updated_at,
    )


def get_booking(db: Session, booking_id: uuid.UUID, user_id: uuid.UUID) -> BookingResponse:
    row = db.execute(
        booking_projection()
        .join(Trip, Booking.trip_id == Trip.id)
        .where(
            Booking.id == booking_id,
            or_(Booking.passenger_id == user_id, Trip.driver_id == user_id),
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Booking not found")
    return serialize_booking(row)


def list_my_bookings(
    db: Session, passenger_id: uuid.UUID, limit: int, offset: int
) -> list[BookingResponse]:
    rows = db.execute(
        booking_projection()
        .where(Booking.passenger_id == passenger_id)
        .order_by(Booking.created_at.desc(), Booking.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return [serialize_booking(row) for row in rows]


def list_incoming_bookings(
    db: Session, driver_id: uuid.UUID, limit: int, offset: int, trip_id: uuid.UUID | None
) -> list[BookingResponse]:
    query = (
        booking_projection()
        .join(Trip, Booking.trip_id == Trip.id)
        .where(Trip.driver_id == driver_id)
    )
    if trip_id is not None:
        query = query.where(Trip.id == trip_id)
    rows = db.execute(
        query.order_by(Booking.created_at.desc(), Booking.id.desc()).limit(limit).offset(offset)
    )
    return [serialize_booking(row) for row in rows]


def create_booking(
    db: Session,
    passenger_id: uuid.UUID,
    data: BookingCreateRequest,
    provider: RoutingProvider | None,
) -> BookingResponse:
    # Route calls run before the trip row is locked; the relevant trip state and
    # matching conditions are checked again under the lock afterwards.
    row = db.execute(trip_projection().where(Trip.id == data.trip_id)).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Trip not found")
    snapshot = serialize_trip(row)
    if snapshot.driver_id == passenger_id:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Cannot book your own trip")
    if snapshot.status != TripStatus.ACTIVE or snapshot.departure_at <= datetime.now(UTC):
        raise HTTPException(status.HTTP_409_CONFLICT, "Trip is not available")
    if data.requested_seats > snapshot.offered_seats:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Too many requested seats")
    endpoint_compatible = (
        db.scalar(
            select(Trip.id).where(
                Trip.id == data.trip_id, *preliminary_route_conditions(data.pickup, data.dropoff)
            )
        )
        is not None
    )
    if provider is None and not endpoint_compatible:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Pickup and dropoff do not match the trip"
        )
    assessment = None
    checked_at = None
    if provider is not None:
        try:
            assessment = assess_route(
                provider,
                snapshot.origin,
                snapshot.destination,
                data.pickup,
                data.dropoff,
                snapshot.max_detour_minutes,
            )
            if assessment.compatible:
                if assessment.baseline is None or assessment.via is None:
                    raise RoutingUnavailable
                road_route(assessment.baseline)
                road_route(assessment.via)
        except RoutingUnavailable:
            assessment = None
        else:
            if not assessment.compatible:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT,
                    "Road route is unavailable or exceeds trip detour limit",
                )
            checked_at = datetime.now(UTC)
    if assessment is None and not endpoint_compatible:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Pickup and dropoff do not match the trip"
        )

    # All booking mutations lock the trip first, so confirmation, cancellation and
    # duplicate requests cannot race past the same availability check.
    trip = db.scalar(select(Trip).where(Trip.id == data.trip_id).with_for_update())
    if trip is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Trip not found")
    if trip.driver_id == passenger_id:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Cannot book your own trip")
    if trip.status != TripStatus.ACTIVE or trip.departure_at <= datetime.now(UTC):
        raise HTTPException(status.HTTP_409_CONFLICT, "Trip is not available")
    if data.requested_seats > trip.offered_seats:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Too many requested seats")
    if (
        assessment is None
        and db.scalar(
            select(Trip.id).where(
                Trip.id == trip.id, *preliminary_route_conditions(data.pickup, data.dropoff)
            )
        )
        is None
    ):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Pickup and dropoff do not match the trip"
        )
    if db.scalar(select(Trip.id).where(Trip.id == trip.id, confirmed_booking_exists())):
        raise HTTPException(status.HTTP_409_CONFLICT, "Trip already has a confirmed booking")
    active_booking = db.scalar(
        select(Booking.id).where(
            Booking.trip_id == trip.id,
            Booking.passenger_id == passenger_id,
            Booking.status.in_([BookingStatus.PENDING, BookingStatus.CONFIRMED]),
        )
    )
    if active_booking is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "You already have an active request")
    booking = Booking(
        trip_id=trip.id,
        passenger_id=passenger_id,
        pickup=point_wkt(data.pickup),
        dropoff=point_wkt(data.dropoff),
        requested_seats=data.requested_seats,
        status=BookingStatus.PENDING,
        route_quality="road_checked" if assessment is not None else "preliminary",
        detour_minutes=assessment.detour_minutes if assessment is not None else None,
        detour_distance_m=assessment.detour_distance_m if assessment is not None else None,
        routing_checked_at=checked_at,
    )
    db.add(booking)
    db.commit()
    return get_booking(db, booking.id, passenger_id)


def _lock_booking(
    db: Session, booking_id: uuid.UUID, user_id: uuid.UUID, *, driver_only: bool
) -> tuple[Trip, Booking]:
    access = (
        Trip.driver_id == user_id
        if driver_only
        else or_(Trip.driver_id == user_id, Booking.passenger_id == user_id)
    )
    trip_id = db.scalar(
        select(Booking.trip_id)
        .join(Trip, Booking.trip_id == Trip.id)
        .where(Booking.id == booking_id, access)
    )
    if trip_id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Booking not found")
    trip = db.scalar(select(Trip).where(Trip.id == trip_id).with_for_update())
    booking = db.scalar(select(Booking).where(Booking.id == booking_id).with_for_update())
    return trip, booking


def confirm_booking(db: Session, booking_id: uuid.UUID, driver_id: uuid.UUID) -> BookingResponse:
    trip, booking = _lock_booking(db, booking_id, driver_id, driver_only=True)
    if trip.status != TripStatus.ACTIVE or trip.departure_at <= datetime.now(UTC):
        raise HTTPException(status.HTTP_409_CONFLICT, "Trip is not available")
    if booking.status != BookingStatus.PENDING:
        raise HTTPException(status.HTTP_409_CONFLICT, "Booking is not pending")
    if booking.requested_seats > trip.offered_seats:
        raise HTTPException(status.HTTP_409_CONFLICT, "Not enough seats")
    if db.scalar(select(Trip.id).where(Trip.id == trip.id, confirmed_booking_exists())):
        raise HTTPException(status.HTTP_409_CONFLICT, "Trip already has a confirmed booking")
    booking.status = BookingStatus.CONFIRMED
    db.commit()
    return get_booking(db, booking_id, driver_id)


def reject_booking(db: Session, booking_id: uuid.UUID, driver_id: uuid.UUID) -> BookingResponse:
    _, booking = _lock_booking(db, booking_id, driver_id, driver_only=True)
    if booking.status != BookingStatus.PENDING:
        raise HTTPException(status.HTTP_409_CONFLICT, "Booking is not pending")
    booking.status = BookingStatus.REJECTED
    db.commit()
    return get_booking(db, booking_id, driver_id)


def cancel_booking(db: Session, booking_id: uuid.UUID, user_id: uuid.UUID) -> BookingResponse:
    _, booking = _lock_booking(db, booking_id, user_id, driver_only=False)
    if booking.status not in (BookingStatus.PENDING, BookingStatus.CONFIRMED):
        raise HTTPException(status.HTTP_409_CONFLICT, "Booking is not active")
    booking.status = BookingStatus.CANCELLED
    db.commit()
    return get_booking(db, booking_id, user_id)
