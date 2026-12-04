"""Regular trips and rides: schedules and the rides they create (ADR 0010).

A schedule does not match anyone by itself. Each day it runs, it becomes an
ordinary trip or passenger request linked to it (``schedule_id``, ``schedule_date``),
which every other part of the service handles as usual. A day's ride is created by
the evening run on the evening before; a day whose evening run is already over
(a schedule created or resumed after it) gets its ride right away and is matched
the ordinary way.
"""

import logging
import uuid
from collections.abc import Iterable
from datetime import date, datetime, time, timedelta

from fastapi import HTTPException, status
from geoalchemy2 import Geometry
from sqlalchemy import any_, cast, delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.passenger_request import PassengerRequest
from app.models.schedule import RideSchedule, ScheduleStatus, TripSchedule
from app.models.trip import Trip
from app.models.vehicle import Vehicle
from app.schemas.passenger_request import PassengerRequestCreate
from app.schemas.schedule import (
    RideScheduleCreate,
    RideScheduleResponse,
    TripScheduleCreate,
    TripScheduleResponse,
)
from app.schemas.trip import Point, TripCreateRequest
from app.services.hubs import resolve_end, resolve_hub
from app.services.notifications import BISHKEK
from app.services.passenger_requests import create_request
from app.services.routing import RoutingProvider
from app.services.trips import create_trip, direct_route, point_wkt

logger = logging.getLogger(__name__)

SCHEDULE_NOT_FOUND = "Schedule not found"


def local_date(moment: datetime) -> date:
    return moment.astimezone(BISHKEK).date()


def local_moment(day: date, at: time) -> datetime:
    """The timezone-aware moment of a wall-clock time in Asia/Bishkek."""
    return datetime.combine(day, at, tzinfo=BISHKEK)


def evening_of(day: date) -> datetime:
    """When the evening run for ``day`` starts: the evening before, Bishkek time."""
    return local_moment(day - timedelta(days=1), get_settings().evening_match_time)


def due_days(now: datetime) -> list[date]:
    """Days whose evening run is over: their rides are created right away."""
    today = local_date(now)
    tomorrow = today + timedelta(days=1)
    return [today, tomorrow] if evening_of(tomorrow) <= now else [today]


def _runs_on(schedule: TripSchedule | RideSchedule, day: date) -> bool:
    return day.isoweekday() in schedule.weekdays and (
        schedule.valid_until is None or day <= schedule.valid_until
    )


def next_at(schedule: TripSchedule | RideSchedule, now: datetime) -> datetime | None:
    if schedule.status != ScheduleStatus.ACTIVE:
        return None
    today = local_date(now)
    for offset in range(8):
        day = today + timedelta(days=offset)
        moment = local_moment(day, schedule.local_time)
        if _runs_on(schedule, day) and moment > now:
            return moment
    return None


def _projection(model, first: str, second: str):
    point_geometry = Geometry(geometry_type="POINT", srid=4326)
    return select(
        model,
        func.ST_X(cast(getattr(model, first), point_geometry)),
        func.ST_Y(cast(getattr(model, first), point_geometry)),
        func.ST_X(cast(getattr(model, second), point_geometry)),
        func.ST_Y(cast(getattr(model, second), point_geometry)),
    )


def _points(row: tuple) -> tuple[Point, Point]:
    _, first_lon, first_lat, second_lon, second_lat = row
    return (
        Point(longitude=first_lon, latitude=first_lat),
        Point(longitude=second_lon, latitude=second_lat),
    )


def _serialize_trip_schedule(row: tuple, now: datetime) -> TripScheduleResponse:
    schedule = row[0]
    origin, destination = _points(row)
    return TripScheduleResponse(
        id=schedule.id,
        driver_id=schedule.driver_id,
        vehicle_id=schedule.vehicle_id,
        origin=origin,
        destination=destination,
        origin_name=schedule.origin_name,
        destination_name=schedule.destination_name,
        origin_hub_id=schedule.origin_hub_id,
        destination_hub_id=schedule.destination_hub_id,
        offered_seats=schedule.offered_seats,
        max_detour_minutes=schedule.max_detour_minutes,
        auto_invite=schedule.auto_invite,
        weekdays=schedule.weekdays,
        local_time=schedule.local_time,
        valid_until=schedule.valid_until,
        status=schedule.status,
        created_at=schedule.created_at,
        next_at=next_at(schedule, now),
    )


def _serialize_ride_schedule(row: tuple, now: datetime) -> RideScheduleResponse:
    schedule = row[0]
    pickup, dropoff = _points(row)
    return RideScheduleResponse(
        id=schedule.id,
        passenger_id=schedule.passenger_id,
        pickup=pickup,
        dropoff=dropoff,
        pickup_hub_id=schedule.pickup_hub_id,
        dropoff_hub_id=schedule.dropoff_hub_id,
        requested_seats=schedule.requested_seats,
        max_walk_minutes=schedule.max_walk_minutes,
        weekdays=schedule.weekdays,
        local_time=schedule.local_time,
        valid_until=schedule.valid_until,
        status=schedule.status,
        created_at=schedule.created_at,
        next_at=next_at(schedule, now),
    )


def _trip_query():
    return _projection(TripSchedule, "origin", "destination")


def _ride_query():
    return _projection(RideSchedule, "pickup", "dropoff")


def _check_end_date(valid_until: date | None, now: datetime) -> None:
    if valid_until is not None and valid_until < local_date(now):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Schedule end date must not be in the past"
        )


# --- Rides of a day ------------------------------------------------------------------


def _trip_of_day(row: tuple, day: date) -> TripCreateRequest:
    schedule = row[0]
    origin, destination = _points(row)
    moment = local_moment(day, schedule.local_time)
    from_hub = schedule.origin_hub_id is not None
    to_hub = schedule.destination_hub_id is not None
    return TripCreateRequest(
        vehicle_id=schedule.vehicle_id,
        origin=None if from_hub else origin,
        origin_hub_id=schedule.origin_hub_id,
        origin_name=None if from_hub else schedule.origin_name,
        destination=None if to_hub else destination,
        destination_hub_id=schedule.destination_hub_id,
        destination_name=None if to_hub else schedule.destination_name,
        departure_at=None if to_hub else moment,
        arrive_by=moment if to_hub else None,
        offered_seats=schedule.offered_seats,
        max_detour_minutes=schedule.max_detour_minutes,
        auto_invite=schedule.auto_invite,
    )


def _ride_of_day(row: tuple, day: date) -> PassengerRequestCreate:
    schedule = row[0]
    pickup, dropoff = _points(row)
    moment = local_moment(day, schedule.local_time)
    to_hub = schedule.dropoff_hub_id is not None
    return PassengerRequestCreate(
        pickup=None if schedule.pickup_hub_id else pickup,
        pickup_hub_id=schedule.pickup_hub_id,
        dropoff=None if to_hub else dropoff,
        dropoff_hub_id=schedule.dropoff_hub_id,
        desired_departure_at=None if to_hub else moment,
        arrive_by=moment if to_hub else None,
        requested_seats=schedule.requested_seats,
        max_walk_minutes=schedule.max_walk_minutes,
    )


def _due(model, ride_model, day: date, ids: Iterable[uuid.UUID] | None):
    """Active schedules running on ``day`` that have no ride for it yet."""
    conditions = [
        model.status == ScheduleStatus.ACTIVE,
        day.isoweekday() == any_(model.weekdays),
        or_(model.valid_until.is_(None), model.valid_until >= day),
        ~select(ride_model.id)
        .where(ride_model.schedule_id == model.id, ride_model.schedule_date == day)
        .exists(),
    ]
    if ids is not None:
        conditions.append(model.id.in_(list(ids)))
    return conditions


def create_rides(
    db: Session,
    days: Iterable[date],
    now: datetime,
    provider: RoutingProvider | None,
    *,
    trip_schedule_ids: Iterable[uuid.UUID] | None = None,
    ride_schedule_ids: Iterable[uuid.UUID] | None = None,
) -> int:
    """Create the missing trips and requests of active schedules for ``days``.

    Each ride is committed on its own; one that cannot be created (its time has
    passed, the vehicle has fewer seats now, no road to a hub) is skipped. The unique
    (schedule, date) pair makes a concurrent second attempt a no-op.
    """
    created = 0
    for day in days:
        # Fetched up front: every ride below commits on its own.
        trips = db.execute(_trip_query().where(*_due(TripSchedule, Trip, day, trip_schedule_ids)))
        for row in trips.all():
            schedule = row[0]
            if local_moment(day, schedule.local_time) <= now:
                continue
            try:
                create_trip(
                    db,
                    schedule.driver_id,
                    _trip_of_day(row, day),
                    provider,
                    schedule_id=schedule.id,
                    schedule_date=day,
                )
                created += 1
            except HTTPException as exc:
                db.rollback()
                logger.warning(
                    "Trip schedule %s: no trip for %s (%s)", schedule.id, day, exc.detail
                )
            except IntegrityError:
                db.rollback()
        rides = db.execute(
            _ride_query().where(*_due(RideSchedule, PassengerRequest, day, ride_schedule_ids))
        )
        for row in rides.all():
            schedule = row[0]
            if local_moment(day, schedule.local_time) <= now:
                continue
            try:
                create_request(
                    db,
                    schedule.passenger_id,
                    _ride_of_day(row, day),
                    schedule_id=schedule.id,
                    schedule_date=day,
                )
                created += 1
            except HTTPException as exc:
                db.rollback()
                logger.warning(
                    "Ride schedule %s: no request for %s (%s)", schedule.id, day, exc.detail
                )
            except IntegrityError:
                db.rollback()
    return created


# --- Driver schedules ----------------------------------------------------------------


def create_trip_schedule(
    db: Session,
    driver_id: uuid.UUID,
    data: TripScheduleCreate,
    provider: RoutingProvider | None,
) -> TripScheduleResponse:
    now = datetime.now(BISHKEK)
    _check_end_date(data.valid_until, now)
    origin_hub = resolve_hub(db, data.origin_hub_id) if data.origin_hub_id else None
    destination_hub = resolve_hub(db, data.destination_hub_id) if data.destination_hub_id else None
    origin = origin_hub.point if origin_hub else data.origin
    destination = destination_hub.point if destination_hub else data.destination
    if origin == destination:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Origin and destination must differ"
        )
    vehicle = db.scalar(
        select(Vehicle).where(Vehicle.id == data.vehicle_id, Vehicle.owner_id == driver_id)
    )
    if vehicle is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Vehicle not found")
    if data.offered_seats > vehicle.passenger_seats:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Too many offered seats")
    # To a hub every day's departure comes from the road time (ADR 0008): check now
    # that there is a road at all.
    if destination_hub is not None:
        direct_route(provider, origin, destination)
    schedule = TripSchedule(
        driver_id=driver_id,
        vehicle_id=vehicle.id,
        origin=point_wkt(origin),
        destination=point_wkt(destination),
        origin_name=origin_hub.short_name if origin_hub else data.origin_name,
        destination_name=destination_hub.short_name if destination_hub else data.destination_name,
        origin_hub_id=data.origin_hub_id,
        destination_hub_id=data.destination_hub_id,
        offered_seats=data.offered_seats,
        max_detour_minutes=data.max_detour_minutes,
        auto_invite=data.auto_invite,
        weekdays=data.weekdays,
        local_time=data.local_time,
        valid_until=data.valid_until,
        status=ScheduleStatus.ACTIVE,
    )
    db.add(schedule)
    db.commit()
    create_rides(
        db, due_days(now), now, provider, trip_schedule_ids=[schedule.id], ride_schedule_ids=[]
    )
    return get_trip_schedule(db, schedule.id, driver_id)


def get_trip_schedule(
    db: Session, schedule_id: uuid.UUID, driver_id: uuid.UUID
) -> TripScheduleResponse:
    row = db.execute(
        _trip_query().where(TripSchedule.id == schedule_id, TripSchedule.driver_id == driver_id)
    ).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, SCHEDULE_NOT_FOUND)
    return _serialize_trip_schedule(row, datetime.now(BISHKEK))


def list_trip_schedules(db: Session, driver_id: uuid.UUID) -> list[TripScheduleResponse]:
    now = datetime.now(BISHKEK)
    rows = db.execute(
        _trip_query()
        .where(TripSchedule.driver_id == driver_id)
        .order_by(TripSchedule.created_at.desc(), TripSchedule.id)
    )
    return [_serialize_trip_schedule(row, now) for row in rows]


def set_trip_schedule_status(
    db: Session,
    schedule_id: uuid.UUID,
    driver_id: uuid.UUID,
    new_status: ScheduleStatus,
    provider: RoutingProvider | None,
) -> TripScheduleResponse:
    schedule = db.scalar(
        select(TripSchedule)
        .where(TripSchedule.id == schedule_id, TripSchedule.driver_id == driver_id)
        .with_for_update()
    )
    if schedule is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, SCHEDULE_NOT_FOUND)
    schedule.status = new_status
    db.commit()
    if new_status == ScheduleStatus.ACTIVE:
        now = datetime.now(BISHKEK)
        create_rides(
            db, due_days(now), now, provider, trip_schedule_ids=[schedule_id], ride_schedule_ids=[]
        )
    return get_trip_schedule(db, schedule_id, driver_id)


def delete_trip_schedule(db: Session, schedule_id: uuid.UUID, driver_id: uuid.UUID) -> None:
    """Trips already created from the schedule stay; the driver cancels them separately."""
    deleted = db.scalar(
        delete(TripSchedule)
        .where(TripSchedule.id == schedule_id, TripSchedule.driver_id == driver_id)
        .returning(TripSchedule.id)
    )
    if deleted is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, SCHEDULE_NOT_FOUND)
    db.commit()


# --- Passenger schedules -------------------------------------------------------------


def create_ride_schedule(
    db: Session, passenger_id: uuid.UUID, data: RideScheduleCreate
) -> RideScheduleResponse:
    now = datetime.now(BISHKEK)
    _check_end_date(data.valid_until, now)
    pickup = resolve_end(db, data.pickup, data.pickup_hub_id)
    dropoff = resolve_end(db, data.dropoff, data.dropoff_hub_id)
    if pickup == dropoff:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Pickup and dropoff must differ")
    schedule = RideSchedule(
        passenger_id=passenger_id,
        pickup=point_wkt(pickup),
        dropoff=point_wkt(dropoff),
        pickup_hub_id=data.pickup_hub_id,
        dropoff_hub_id=data.dropoff_hub_id,
        requested_seats=data.requested_seats,
        max_walk_minutes=data.max_walk_minutes,
        weekdays=data.weekdays,
        local_time=data.local_time,
        valid_until=data.valid_until,
        status=ScheduleStatus.ACTIVE,
    )
    db.add(schedule)
    db.commit()
    create_rides(
        db, due_days(now), now, None, trip_schedule_ids=[], ride_schedule_ids=[schedule.id]
    )
    return get_ride_schedule(db, schedule.id, passenger_id)


def get_ride_schedule(
    db: Session, schedule_id: uuid.UUID, passenger_id: uuid.UUID
) -> RideScheduleResponse:
    row = db.execute(
        _ride_query().where(
            RideSchedule.id == schedule_id, RideSchedule.passenger_id == passenger_id
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, SCHEDULE_NOT_FOUND)
    return _serialize_ride_schedule(row, datetime.now(BISHKEK))


def list_ride_schedules(db: Session, passenger_id: uuid.UUID) -> list[RideScheduleResponse]:
    now = datetime.now(BISHKEK)
    rows = db.execute(
        _ride_query()
        .where(RideSchedule.passenger_id == passenger_id)
        .order_by(RideSchedule.created_at.desc(), RideSchedule.id)
    )
    return [_serialize_ride_schedule(row, now) for row in rows]


def set_ride_schedule_status(
    db: Session, schedule_id: uuid.UUID, passenger_id: uuid.UUID, new_status: ScheduleStatus
) -> RideScheduleResponse:
    schedule = db.scalar(
        select(RideSchedule)
        .where(RideSchedule.id == schedule_id, RideSchedule.passenger_id == passenger_id)
        .with_for_update()
    )
    if schedule is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, SCHEDULE_NOT_FOUND)
    schedule.status = new_status
    db.commit()
    if new_status == ScheduleStatus.ACTIVE:
        now = datetime.now(BISHKEK)
        create_rides(
            db, due_days(now), now, None, trip_schedule_ids=[], ride_schedule_ids=[schedule_id]
        )
    return get_ride_schedule(db, schedule_id, passenger_id)


def delete_ride_schedule(db: Session, schedule_id: uuid.UUID, passenger_id: uuid.UUID) -> None:
    """Requests already created from the schedule stay; the passenger cancels them."""
    deleted = db.scalar(
        delete(RideSchedule)
        .where(RideSchedule.id == schedule_id, RideSchedule.passenger_id == passenger_id)
        .returning(RideSchedule.id)
    )
    if deleted is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, SCHEDULE_NOT_FOUND)
    db.commit()
