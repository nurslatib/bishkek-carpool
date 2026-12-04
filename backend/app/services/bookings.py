import uuid
from datetime import UTC, datetime

from fastapi import HTTPException, status
from geoalchemy2 import Geometry
from sqlalchemy import and_, cast, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from app.models.booking import Booking, BookingInitiator, BookingStatus
from app.models.notification import NotificationKind
from app.models.passenger_request import PassengerRequest, PassengerRequestStatus
from app.models.trip import Trip, TripStatus
from app.models.user import User
from app.models.vehicle import Vehicle
from app.schemas.booking import (
    BookingCreateRequest,
    BookingResponse,
    BookingTrip,
    InvitationCreateRequest,
)
from app.schemas.trip import Point
from app.services.group_planning import BookedRide
from app.services.matching import preliminary_route_conditions
from app.services.notifications import notify
from app.services.passenger_requests import request_moment, request_projection, serialize_request
from app.services.routing import RoutingProvider, RoutingUnavailable, assess_route, road_route
from app.services.trip_plan import (
    booking_ride,
    held_booking_ids,
    held_rides,
    route_with_rides,
    taken_seats,
)
from app.services.trips import get_trip, point_wkt, serialize_trip, trip_projection
from app.services.virtual_stops import walk_limit_seconds

TRIP_CHANGED = "Confirmed passengers of the trip changed meanwhile; retry"
INVITATION_EXPIRED = "Invitation has expired"


def booking_projection():
    """Booking with its trip summary; ``Trip`` is joined for callers' filters."""
    point_geometry = Geometry(geometry_type="POINT", srid=4326)
    driver = aliased(User)
    passenger = aliased(User)
    return (
        select(
            Booking,
            func.ST_X(cast(Booking.pickup, point_geometry)),
            func.ST_Y(cast(Booking.pickup, point_geometry)),
            func.ST_X(cast(Booking.dropoff, point_geometry)),
            func.ST_Y(cast(Booking.dropoff, point_geometry)),
            Trip.origin_name,
            Trip.destination_name,
            Trip.departure_at,
            Trip.arrive_by,
            Trip.status,
            driver.name,
            Vehicle.make_model,
            Vehicle.color,
            passenger.name,
            driver.telegram_username,
            passenger.telegram_username,
        )
        .join(Trip, Booking.trip_id == Trip.id)
        .join(driver, Trip.driver_id == driver.id)
        .join(Vehicle, Trip.vehicle_id == Vehicle.id)
        .join(passenger, Booking.passenger_id == passenger.id)
    )


def serialize_booking(row: tuple) -> BookingResponse:
    (
        booking,
        pickup_lon,
        pickup_lat,
        dropoff_lon,
        dropoff_lat,
        origin_name,
        destination_name,
        departure_at,
        arrive_by,
        trip_status,
        driver_name,
        make_model,
        color,
        passenger_name,
        driver_username,
        passenger_username,
    ) = row
    # Participants of a confirmed ride may write to each other; until then, no contact.
    confirmed = booking.status == BookingStatus.CONFIRMED
    return BookingResponse(
        id=booking.id,
        trip_id=booking.trip_id,
        passenger_id=booking.passenger_id,
        passenger_request_id=booking.passenger_request_id,
        initiated_by=booking.initiated_by,
        pickup=Point(longitude=pickup_lon, latitude=pickup_lat),
        dropoff=Point(longitude=dropoff_lon, latitude=dropoff_lat),
        requested_seats=booking.requested_seats,
        status=booking.status,
        route_quality=booking.route_quality,
        detour_minutes=booking.detour_minutes,
        detour_distance_m=booking.detour_distance_m,
        routing_checked_at=booking.routing_checked_at,
        expires_at=booking.expires_at,
        created_at=booking.created_at,
        updated_at=booking.updated_at,
        trip=BookingTrip(
            origin_name=origin_name,
            destination_name=destination_name,
            departure_at=departure_at,
            arrive_by=arrive_by,
            status=trip_status,
            driver_name=driver_name,
            vehicle_make_model=make_model,
            vehicle_color=color,
            driver_telegram_username=driver_username if confirmed else None,
        ),
        passenger_name=passenger_name,
        passenger_telegram_username=passenger_username if confirmed else None,
    )


def get_booking(db: Session, booking_id: uuid.UUID, user_id: uuid.UUID) -> BookingResponse:
    row = db.execute(
        booking_projection().where(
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
    query = booking_projection().where(Trip.driver_id == driver_id)
    if trip_id is not None:
        query = query.where(Trip.id == trip_id)
    rows = db.execute(
        query.order_by(Booking.created_at.desc(), Booking.id.desc()).limit(limit).offset(offset)
    )
    return [serialize_booking(row) for row in rows]


def _require_open_trip(trip_status: str, departure_at: datetime) -> None:
    if trip_status != TripStatus.ACTIVE or departure_at <= datetime.now(UTC):
        raise HTTPException(status.HTTP_409_CONFLICT, "Trip is not available")


def _router_unavailable() -> HTTPException:
    return HTTPException(
        status.HTTP_503_SERVICE_UNAVAILABLE, "Road router is unavailable; try again later"
    )


def _request_matched(
    db: Session, request_id: uuid.UUID, except_booking: uuid.UUID | None = None
) -> bool:
    query = select(Booking.id).where(
        Booking.passenger_request_id == request_id,
        Booking.status == BookingStatus.CONFIRMED,
    )
    if except_booking is not None:
        query = query.where(Booking.id != except_booking)
    return db.scalar(query.limit(1)) is not None


def _commit(db: Session) -> None:
    # The seat trigger and the one-confirmed-per-request index are the last line of
    # defence when two transactions race past the service checks.
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Seats or the passenger request were just taken; retry"
        ) from exc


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
    _require_open_trip(snapshot.status, snapshot.departure_at)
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
    _require_open_trip(trip.status, trip.departure_at)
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
    if taken_seats(db, trip.id) + data.requested_seats > trip.offered_seats:
        raise HTTPException(status.HTTP_409_CONFLICT, "Not enough free seats on the trip")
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
        initiated_by=BookingInitiator.PASSENGER,
        route_quality="road_checked" if assessment is not None else "preliminary",
        detour_minutes=assessment.detour_minutes if assessment is not None else None,
        detour_distance_m=assessment.detour_distance_m if assessment is not None else None,
        routing_checked_at=checked_at,
    )
    db.add(booking)
    db.flush()
    notify(db, [(booking.id, trip.driver_id, NotificationKind.BOOKING_REQUESTED)])
    _commit(db)
    return get_booking(db, booking.id, passenger_id)


def _check_walk(
    walking_provider: RoutingProvider | None,
    start: Point,
    end: Point,
    limit_seconds: float,
    *,
    pickup: bool,
) -> None:
    """A virtual stop must be within the passenger's walking limit (ADR 0009)."""
    if walking_provider is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Walking router is required for a pickup away from the passenger's start"
            if pickup
            else "Walking router is required for a dropoff away from the passenger's destination",
        )
    try:
        walk = walking_provider.route((start, end))
        if walk is not None:
            road_route(walk)
    except RoutingUnavailable as exc:
        raise _router_unavailable() from exc
    if walk is None or walk.duration_s > limit_seconds:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Pickup is too far to walk from the passenger's start"
            if pickup
            else "Dropoff is too far to walk to the passenger's destination",
        )


def create_invitation(
    db: Session,
    trip_id: uuid.UUID,
    driver_id: uuid.UUID,
    data: InvitationCreateRequest,
    provider: RoutingProvider | None,
    walking_provider: RoutingProvider | None,
) -> BookingResponse:
    """The driver offers a seat to a passenger request; the passenger decides."""
    trip = get_trip(db, trip_id, driver_id)
    _require_open_trip(trip.status, trip.departure_at)
    row = db.execute(
        request_projection().where(PassengerRequest.id == data.passenger_request_id)
    ).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Passenger request not found")
    request = serialize_request(row)
    if request.passenger_id == driver_id:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Cannot invite yourself")
    if request.status != PassengerRequestStatus.ACTIVE or request_moment(request) <= datetime.now(
        UTC
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, "Passenger request is not active")
    # A rider to a hub only fits a trip to the same hub that arrives by their deadline;
    # the trip's detour limit then keeps its own deadline (ADR 0008).
    if request.arrive_by is not None and (
        trip.destination_hub_id != request.dropoff_hub_id or trip.arrive_by > request.arrive_by
    ):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Trip does not arrive at the passenger's hub in time",
        )
    if request.requested_seats > trip.offered_seats:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Too many requested seats")
    if _request_matched(db, request.id):
        raise HTTPException(status.HTTP_409_CONFLICT, "Passenger request is already matched")
    if provider is None:
        raise _router_unavailable()
    pickup = data.pickup or request.pickup
    dropoff = data.dropoff or request.dropoff
    if pickup == dropoff:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Pickup and dropoff must differ")
    # Virtual stops (ADR 0009): never at a hub, always within the passenger's walk.
    if (pickup != request.pickup and request.pickup_hub_id is not None) or (
        dropoff != request.dropoff and request.dropoff_hub_id is not None
    ):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "A stop at a hub cannot be moved"
        )
    walk_limit = walk_limit_seconds(request.max_walk_minutes)
    if pickup != request.pickup:
        _check_walk(walking_provider, request.pickup, pickup, walk_limit, pickup=True)
    if dropoff != request.dropoff:
        _check_walk(walking_provider, dropoff, request.dropoff, walk_limit, pickup=False)

    # Passengers holding seats stay in the route: confirmed and live evening invitations.
    others = held_rides(db, trip.id)
    invited = BookedRide(
        id=request.id,
        pickup=pickup,
        dropoff=dropoff,
        requested_seats=request.requested_seats,
        desired_departure_at=request.desired_departure_at,
    )
    try:
        combined = route_with_rides(trip, [*others, invited], provider)
    except RoutingUnavailable as exc:
        raise _router_unavailable() from exc
    if combined is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Passenger does not fit the trip's detour, pickup time window or seats",
        )
    checked_at = datetime.now(UTC)

    # Lock order everywhere: trip, then passenger request, then bookings.
    locked_trip = db.scalar(select(Trip).where(Trip.id == trip.id).with_for_update())
    _require_open_trip(locked_trip.status, locked_trip.departure_at)
    locked_request = db.scalar(
        select(PassengerRequest).where(PassengerRequest.id == request.id).with_for_update(read=True)
    )
    if locked_request.status != PassengerRequestStatus.ACTIVE or request_moment(
        locked_request
    ) <= datetime.now(UTC):
        raise HTTPException(status.HTTP_409_CONFLICT, "Passenger request is not active")
    if _request_matched(db, request.id):
        raise HTTPException(status.HTTP_409_CONFLICT, "Passenger request is already matched")
    if held_booking_ids(db, trip.id) != {ride.id for ride in others}:
        raise HTTPException(status.HTTP_409_CONFLICT, TRIP_CHANGED)
    if taken_seats(db, trip.id) + request.requested_seats > locked_trip.offered_seats:
        raise HTTPException(status.HTTP_409_CONFLICT, "Not enough free seats on the trip")
    active_booking = db.scalar(
        select(Booking.id).where(
            Booking.trip_id == trip.id,
            Booking.passenger_id == request.passenger_id,
            Booking.status.in_([BookingStatus.PENDING, BookingStatus.CONFIRMED]),
        )
    )
    if active_booking is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Passenger already has an active booking on this trip"
        )
    booking = Booking(
        trip_id=trip.id,
        passenger_id=request.passenger_id,
        passenger_request_id=request.id,
        initiated_by=BookingInitiator.DRIVER,
        pickup=point_wkt(pickup),
        dropoff=point_wkt(dropoff),
        requested_seats=request.requested_seats,
        status=BookingStatus.PENDING,
        # For an invitation the detour is that of the whole route with every
        # passenger already confirmed, as checked at invitation time.
        route_quality="road_checked",
        detour_minutes=combined.detour_minutes,
        detour_distance_m=combined.detour_distance_m,
        routing_checked_at=checked_at,
    )
    db.add(booking)
    db.flush()
    notify(db, [(booking.id, booking.passenger_id, NotificationKind.INVITATION_RECEIVED)])
    _commit(db)
    return get_booking(db, booking.id, driver_id)


def _access(user_id: uuid.UUID, *, deciding: bool):
    if not deciding:
        return or_(Trip.driver_id == user_id, Booking.passenger_id == user_id)
    # Whoever did not create the booking confirms or rejects it.
    return or_(
        and_(Booking.initiated_by == BookingInitiator.PASSENGER, Trip.driver_id == user_id),
        and_(Booking.initiated_by == BookingInitiator.DRIVER, Booking.passenger_id == user_id),
    )


def _accessible_trip_id(
    db: Session, booking_id: uuid.UUID, user_id: uuid.UUID, *, deciding: bool
) -> uuid.UUID:
    trip_id = db.scalar(
        select(Booking.trip_id)
        .join(Trip, Booking.trip_id == Trip.id)
        .where(Booking.id == booking_id, _access(user_id, deciding=deciding))
    )
    if trip_id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Booking not found")
    return trip_id


def _lock_booking(
    db: Session, booking_id: uuid.UUID, user_id: uuid.UUID, *, deciding: bool
) -> tuple[Trip, Booking]:
    trip_id = _accessible_trip_id(db, booking_id, user_id, deciding=deciding)
    trip = db.scalar(select(Trip).where(Trip.id == trip_id).with_for_update())
    booking = db.scalar(select(Booking).where(Booking.id == booking_id).with_for_update())
    return trip, booking


def _withdraw_other_invitations(db: Session, booking: Booking) -> None:
    """The request is matched now; its other pending invitations are moot.

    SKIP LOCKED avoids waiting on (and deadlocking with) a booking another
    transaction is changing; the unique index still rejects a second confirmation.
    """
    others = db.execute(
        select(Booking.id, Trip.driver_id)
        .join(Trip, Booking.trip_id == Trip.id)
        .where(
            Booking.passenger_request_id == booking.passenger_request_id,
            Booking.id != booking.id,
            Booking.status == BookingStatus.PENDING,
        )
        .with_for_update(of=Booking, skip_locked=True)
    ).all()
    db.execute(
        update(Booking)
        .where(Booking.id.in_([row.id for row in others]))
        .values(status=BookingStatus.CANCELLED, updated_at=func.now()),
        execution_options={"synchronize_session": False},
    )
    # For those drivers the passenger has, in effect, declined their invitation.
    notify(db, [(row.id, row.driver_id, NotificationKind.INVITATION_DECLINED) for row in others])


def confirm_booking(
    db: Session,
    booking_id: uuid.UUID,
    user_id: uuid.UUID,
    provider: RoutingProvider | None,
) -> BookingResponse:
    trip_id = _accessible_trip_id(db, booking_id, user_id, deciding=True)
    # With a router, the driver's route through every passenger holding seats must stay
    # within the trip's limits. It is computed before locking and the set of
    # passengers it was computed for is re-checked under the lock.
    checked_ids = None
    if provider is not None:
        others = [ride for ride in held_rides(db, trip_id) if ride.id != booking_id]
        checked_ids = {ride.id for ride in others}
        if others:
            snapshot = serialize_trip(db.execute(trip_projection().where(Trip.id == trip_id)).one())
            try:
                combined = route_with_rides(
                    snapshot, [*others, booking_ride(db, booking_id)], provider
                )
            except RoutingUnavailable as exc:
                raise _router_unavailable() from exc
            if combined is None:
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    "Route with all confirmed passengers exceeds the trip's detour, "
                    "pickup time window or seats",
                )

    trip, booking = _lock_booking(db, booking_id, user_id, deciding=True)
    _require_open_trip(trip.status, trip.departure_at)
    if booking.status != BookingStatus.PENDING:
        raise HTTPException(status.HTTP_409_CONFLICT, "Booking is not pending")
    if booking.expires_at is not None and booking.expires_at <= datetime.now(UTC):
        raise HTTPException(status.HTTP_409_CONFLICT, INVITATION_EXPIRED)
    # A live evening invitation already holds its own seats: do not count them twice.
    if (
        taken_seats(db, trip.id, excluding=booking.id) + booking.requested_seats
        > trip.offered_seats
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, "Not enough seats")
    if (
        checked_ids is not None
        and held_booking_ids(db, trip.id, excluding=booking.id) != checked_ids
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, TRIP_CHANGED)
    if booking.passenger_request_id is not None and _request_matched(
        db, booking.passenger_request_id, except_booking=booking.id
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, "Passenger request is already matched")
    booking.status = BookingStatus.CONFIRMED
    if booking.passenger_request_id is not None:
        _withdraw_other_invitations(db, booking)
    if booking.initiated_by == BookingInitiator.PASSENGER:
        notify(db, [(booking.id, booking.passenger_id, NotificationKind.BOOKING_CONFIRMED)])
    else:
        notify(db, [(booking.id, trip.driver_id, NotificationKind.INVITATION_ACCEPTED)])
    _commit(db)
    return get_booking(db, booking_id, user_id)


def reject_booking(db: Session, booking_id: uuid.UUID, user_id: uuid.UUID) -> BookingResponse:
    trip, booking = _lock_booking(db, booking_id, user_id, deciding=True)
    if booking.status != BookingStatus.PENDING:
        raise HTTPException(status.HTTP_409_CONFLICT, "Booking is not pending")
    booking.status = BookingStatus.REJECTED
    if booking.initiated_by == BookingInitiator.PASSENGER:
        notify(db, [(booking.id, booking.passenger_id, NotificationKind.BOOKING_REJECTED)])
    else:
        notify(db, [(booking.id, trip.driver_id, NotificationKind.INVITATION_DECLINED)])
    db.commit()
    return get_booking(db, booking_id, user_id)


def cancel_booking(db: Session, booking_id: uuid.UUID, user_id: uuid.UUID) -> BookingResponse:
    trip, booking = _lock_booking(db, booking_id, user_id, deciding=False)
    if booking.status not in (BookingStatus.PENDING, BookingStatus.CONFIRMED):
        raise HTTPException(status.HTTP_409_CONFLICT, "Booking is not active")
    by_driver = trip.driver_id == user_id
    # Withdrawing one's own pending request or invitation tells the other side nothing new.
    withdrawn = booking.status == BookingStatus.PENDING and booking.initiated_by == (
        BookingInitiator.DRIVER if by_driver else BookingInitiator.PASSENGER
    )
    booking.status = BookingStatus.CANCELLED
    if not withdrawn:
        notify(
            db,
            [
                (booking.id, booking.passenger_id, NotificationKind.CANCELLED_BY_DRIVER)
                if by_driver
                else (booking.id, trip.driver_id, NotificationKind.CANCELLED_BY_PASSENGER)
            ],
        )
    db.commit()
    return get_booking(db, booking_id, user_id)
