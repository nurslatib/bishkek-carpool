import json
import math
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from fastapi import HTTPException, status
from geoalchemy2 import Geography, Geometry
from sqlalchemy import and_, case, cast, func, or_, select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.booking import Booking, BookingStatus
from app.models.notification import NotificationKind
from app.models.passenger_request import PassengerRequest, PassengerRequestStatus
from app.models.trip import Trip, TripStatus
from app.schemas.booking import BookingRef
from app.schemas.passenger_request import (
    PassengerMatch,
    PassengerMatchResponse,
    PassengerRequestCreate,
    PassengerRequestResponse,
)
from app.schemas.trip import Point, RoadRoute, TripResponse
from app.services.group_planning import (
    CORRIDORS_M,
    BookedRide,
    Candidate,
    GroupPlan,
    fixed_candidate,
    plan_group,
)
from app.services.hubs import resolve_end
from app.services.notifications import notify
from app.services.routing import RouteMetrics, RoutingProvider, RoutingUnavailable, road_route
from app.services.trip_plan import held_rides, holds_seats
from app.services.trips import get_trip, point_wkt
from app.services.virtual_stops import (
    closest_on_line,
    stop_options,
    walk_limit_seconds,
    walk_pairs,
    walk_times,
)

ACTIVE_BOOKING = (BookingStatus.PENDING, BookingStatus.CONFIRMED)
# The evening run leaves alone a passenger who already rides or is invited this close
# to the request's time (ADR 0010).
BUSY_WINDOW = timedelta(hours=2)


def request_projection():
    point_geometry = Geometry(geometry_type="POINT", srid=4326)
    return select(
        PassengerRequest,
        func.ST_X(cast(PassengerRequest.pickup, point_geometry)),
        func.ST_Y(cast(PassengerRequest.pickup, point_geometry)),
        func.ST_X(cast(PassengerRequest.dropoff, point_geometry)),
        func.ST_Y(cast(PassengerRequest.dropoff, point_geometry)),
    )


def serialize_request(row: tuple) -> PassengerRequestResponse:
    request, pickup_lon, pickup_lat, dropoff_lon, dropoff_lat = row[:5]
    return PassengerRequestResponse(
        id=request.id,
        passenger_id=request.passenger_id,
        pickup=Point(longitude=pickup_lon, latitude=pickup_lat),
        dropoff=Point(longitude=dropoff_lon, latitude=dropoff_lat),
        pickup_hub_id=request.pickup_hub_id,
        dropoff_hub_id=request.dropoff_hub_id,
        desired_departure_at=request.desired_departure_at,
        arrive_by=request.arrive_by,
        requested_seats=request.requested_seats,
        max_walk_minutes=request.max_walk_minutes,
        status=request.status,
        schedule_id=request.schedule_id,
        created_at=request.created_at,
    )


def request_moment(request: PassengerRequest | PassengerRequestResponse) -> datetime:
    """When the ride is due: the pickup time, or the arrival deadline at a hub."""
    return request.desired_departure_at or request.arrive_by


def create_request(
    db: Session,
    passenger_id: uuid.UUID,
    data: PassengerRequestCreate,
    *,
    schedule_id: uuid.UUID | None = None,
    schedule_date: date | None = None,
) -> PassengerRequestResponse:
    if (data.desired_departure_at or data.arrive_by) <= datetime.now(UTC):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Desired time must be in the future"
        )
    pickup = resolve_end(db, data.pickup, data.pickup_hub_id)
    dropoff = resolve_end(db, data.dropoff, data.dropoff_hub_id)
    if pickup == dropoff:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Pickup and dropoff must differ")
    request = PassengerRequest(
        passenger_id=passenger_id,
        pickup=point_wkt(pickup),
        dropoff=point_wkt(dropoff),
        pickup_hub_id=data.pickup_hub_id,
        dropoff_hub_id=data.dropoff_hub_id,
        desired_departure_at=data.desired_departure_at,
        arrive_by=data.arrive_by,
        requested_seats=data.requested_seats,
        max_walk_minutes=data.max_walk_minutes,
        status=PassengerRequestStatus.ACTIVE,
        schedule_id=schedule_id,
        schedule_date=schedule_date,
    )
    db.add(request)
    db.commit()
    return get_request(db, request.id, passenger_id)


def get_request(
    db: Session, request_id: uuid.UUID, passenger_id: uuid.UUID
) -> PassengerRequestResponse:
    row = db.execute(
        request_projection().where(
            PassengerRequest.id == request_id, PassengerRequest.passenger_id == passenger_id
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Passenger request not found")
    return serialize_request(row)


def list_my_requests(db: Session, passenger_id: uuid.UUID) -> list[PassengerRequestResponse]:
    rows = db.execute(
        request_projection()
        .where(PassengerRequest.passenger_id == passenger_id)
        .order_by(PassengerRequest.created_at.desc(), PassengerRequest.id.desc())
        .limit(50)
    )
    return [serialize_request(row) for row in rows]


def cancel_request(
    db: Session, request_id: uuid.UUID, passenger_id: uuid.UUID
) -> PassengerRequestResponse:
    request = db.scalar(
        select(PassengerRequest)
        .where(PassengerRequest.id == request_id, PassengerRequest.passenger_id == passenger_id)
        .with_for_update()
    )
    if request is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Passenger request not found")
    if request.status != PassengerRequestStatus.ACTIVE:
        raise HTTPException(status.HTTP_409_CONFLICT, "Passenger request is not active")
    request.status = PassengerRequestStatus.CANCELLED
    # Invitations and the ride answering this request lose their purpose with it.
    affected = db.execute(
        select(Booking.id, Booking.status, Trip.driver_id)
        .join(Trip, Booking.trip_id == Trip.id)
        .where(Booking.passenger_request_id == request.id, Booking.status.in_(ACTIVE_BOOKING))
        .with_for_update(of=Booking)
    ).all()
    db.execute(
        update(Booking)
        .where(Booking.id.in_([row.id for row in affected]))
        .values(status=BookingStatus.CANCELLED, updated_at=func.now()),
        execution_options={"synchronize_session": False},
    )
    # A pending booking of a request is a driver's invitation the passenger now declines.
    notify(
        db,
        [
            (
                row.id,
                row.driver_id,
                NotificationKind.CANCELLED_BY_PASSENGER
                if row.status == BookingStatus.CONFIRMED
                else NotificationKind.INVITATION_DECLINED,
            )
            for row in affected
        ],
    )
    db.commit()
    return get_request(db, request_id, passenger_id)


def _local_side(coordinates: list[tuple[float, float]], pickup: Point) -> int:
    """Only an unambiguous local tangent may act as a final tie-breaker."""
    scale = math.cos(math.radians(pickup.latitude))
    x, y = pickup.longitude * scale, pickup.latitude
    closest: list[tuple[float, float]] = []
    for (lon_a, lat_a), (lon_b, lat_b) in zip(coordinates, coordinates[1:], strict=False):
        ax, ay, bx, by = lon_a * scale, lat_a, lon_b * scale, lat_b
        dx, dy = bx - ax, by - ay
        length = dx * dx + dy * dy
        if length < 1e-15:
            continue
        fraction = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / length))
        cross = dx * (y - ay) - dy * (x - ax)
        distance = math.hypot(x - ax - fraction * dx, y - ay - fraction * dy)
        closest.append((distance, cross))
    if not closest:
        return 0
    closest.sort(key=lambda item: item[0])
    # Two equally near road sections or a point on the centreline have no useful side.
    if abs(closest[0][1]) < 1e-11 or (
        len(closest) > 1
        and closest[1][0] - closest[0][0] < 0.00003
        and closest[0][1] * closest[1][1] < 0
    ):
        return 0
    return 1 if closest[0][1] > 0 else -1


def request_moment_column():
    """SQL twin of ``request_moment``."""
    return func.coalesce(PassengerRequest.desired_departure_at, PassengerRequest.arrive_by)


def not_busy():
    """Conditions on ``PassengerRequest`` for the evening run (ADR 0010).

    The request has no booking or invitation yet, and its passenger has no active
    booking on any trip leaving within ``BUSY_WINDOW`` of the request's time.
    """
    moment = request_moment_column()
    return (
        ~select(Booking.id)
        .where(
            Booking.passenger_request_id == PassengerRequest.id,
            Booking.status.in_(ACTIVE_BOOKING),
        )
        .exists(),
        ~select(Booking.id)
        .join(Trip, Booking.trip_id == Trip.id)
        .where(
            Booking.passenger_id == PassengerRequest.passenger_id,
            Booking.status.in_(ACTIVE_BOOKING),
            Trip.departure_at.between(moment - BUSY_WINDOW, moment + BUSY_WINDOW),
        )
        .exists(),
    )


def _candidate_rows(
    db: Session,
    line,
    trip: TripResponse,
    driver_id: uuid.UUID,
    radius: int,
    limit: int,
    offset: int,
    window: timedelta,
    arrival_window: timedelta,
    baseline_seconds: float,
    free_seats: int,
    evening: bool,
):
    now = datetime.now(UTC)
    # A pickup time must fit the trip's departure; a hub deadline must not be earlier
    # than the trip's own and not much later (ADR 0008).
    by_pickup_time = and_(
        PassengerRequest.desired_departure_at > now,
        PassengerRequest.desired_departure_at >= trip.departure_at - window,
        PassengerRequest.desired_departure_at
        <= trip.departure_at
        + timedelta(seconds=baseline_seconds, minutes=trip.max_detour_minutes)
        + window,
    )
    time_fits = by_pickup_time
    hub_first = []
    if trip.destination_hub_id is not None:
        time_fits = or_(
            by_pickup_time,
            and_(
                PassengerRequest.dropoff_hub_id == trip.destination_hub_id,
                PassengerRequest.arrive_by >= trip.arrive_by,
                PassengerRequest.arrive_by <= trip.arrive_by + arrival_window,
            ),
        )
        hub_first.append(
            case((PassengerRequest.dropoff_hub_id == trip.destination_hub_id, 0), else_=1)
        )
    if trip.origin_hub_id is not None:
        hub_first.append(case((PassengerRequest.pickup_hub_id == trip.origin_hub_id, 0), else_=1))
    geography = cast(line, Geography(geometry_type="LINESTRING", srid=4326))
    point_geometry = Geometry(geometry_type="POINT", srid=4326)
    # Candidate virtual stops: the route points nearest to the passenger's own points.
    to_dropoff = closest_on_line(line, cast(PassengerRequest.dropoff, point_geometry))
    to_pickup = closest_on_line(line, cast(PassengerRequest.pickup, point_geometry))
    query = (
        request_projection()
        .add_columns(
            func.ST_Distance(PassengerRequest.pickup, geography),
            func.ST_Distance(PassengerRequest.dropoff, geography),
            func.ST_X(to_dropoff),
            func.ST_Y(to_dropoff),
            func.ST_X(to_pickup),
            func.ST_Y(to_pickup),
        )
        .where(
            PassengerRequest.status == PassengerRequestStatus.ACTIVE,
            PassengerRequest.passenger_id != driver_id,
            time_fits,
            PassengerRequest.requested_seats <= free_seats,
            func.ST_DWithin(PassengerRequest.pickup, geography, radius),
            # Already matched to some trip: not available to other drivers.
            ~select(Booking.id)
            .where(
                Booking.passenger_request_id == PassengerRequest.id,
                Booking.status == BookingStatus.CONFIRMED,
            )
            .exists(),
            # Already in this trip's route under another request, a direct booking or
            # a live evening invitation.
            ~select(Booking.id)
            .where(
                Booking.trip_id == trip.id,
                Booking.passenger_id == PassengerRequest.passenger_id,
                holds_seats(),
            )
            .exists(),
            *(not_busy() if evening else ()),
        )
        # Riders of the trip's own hub first, so the bounded candidate list is spent on them.
        .order_by(
            *hub_first, func.ST_Distance(PassengerRequest.pickup, geography), PassengerRequest.id
        )
        .limit(limit)
        .offset(offset)
    )
    return db.execute(query).all()


@dataclass
class PassengerPlan:
    """The driver's group proposal, or why there is none (``reason``).

    ``held`` are the trip's passengers already holding seats; they are fixed in the
    plan and its ``rides`` include them.
    """

    reason: str | None
    baseline: RouteMetrics | None = None
    baseline_route: RoadRoute | None = None
    held: list[BookedRide] = field(default_factory=list)
    plan: GroupPlan | None = None


def plan_passengers(
    db: Session,
    trip: TripResponse,
    provider: RoutingProvider | None,
    walking_provider: RoutingProvider | None,
    limit: int,
    offset: int,
    *,
    evening: bool = False,
) -> PassengerPlan:
    """Plan passenger requests into an available trip (ADRs 0005, 0009).

    Shared by the driver's proposal and the evening run; the run (``evening``) also
    skips requests already answered and passengers busy at that time (ADR 0010).
    """
    settings = get_settings()
    if provider is None:
        return PassengerPlan("router_unavailable")
    try:
        baseline = provider.route((trip.origin, trip.destination))
        if baseline is None:
            return PassengerPlan("no_route")
        baseline_route = road_route(baseline)
        if len(baseline.legs) != 1:
            raise RoutingUnavailable
    except RoutingUnavailable:
        return PassengerPlan("router_unavailable")
    if walking_provider is None:
        return PassengerPlan("walking_router_unavailable", baseline, baseline_route)

    line = func.ST_GeomFromGeoJSON(json.dumps(baseline_route.geometry.model_dump()))
    simple_line = db.scalar(select(func.ST_IsSimple(line)))
    window = timedelta(minutes=settings.matching_time_window_minutes)
    # Passengers holding seats stay in the route; new ones are planned around them.
    held = held_rides(db, trip.id)
    fixed = [fixed_candidate(ride) for ride in held]
    free_seats = trip.offered_seats - sum(ride.requested_seats for ride in held)
    candidates: list[Candidate] = []
    processed: set[uuid.UUID] = set()
    try:
        for radius in CORRIDORS_M:
            rows = _candidate_rows(
                db,
                line,
                trip,
                trip.driver_id,
                radius,
                min(limit, 12),
                offset,
                window,
                timedelta(minutes=settings.matching_arrival_window_minutes),
                baseline.duration_s,
                free_seats,
                evening,
            )
            fresh = []
            for row in rows:
                request = serialize_request(row)
                if request.id in processed:
                    continue
                processed.add(request.id)
                # A hub is a shared stop: its end is never moved (ADR 0009).
                fresh.append(
                    (
                        row,
                        request,
                        ()
                        if request.pickup_hub_id is not None
                        else (Point(longitude=row[9], latitude=row[10]),),
                        ()
                        if request.dropoff_hub_id is not None
                        else (Point(longitude=row[7], latitude=row[8]), trip.destination),
                    )
                )
            # Every walk of these candidates in one foot request (ADR 0011).
            walks = walk_times(
                walking_provider,
                [
                    pair
                    for _, request, pickup_stops, dropoff_stops in fresh
                    if walk_limit_seconds(request.max_walk_minutes) > 0
                    for pair in (
                        *walk_pairs(
                            request.pickup, pickup_stops, walk_to_own=False, avoid=request.dropoff
                        ),
                        *walk_pairs(
                            request.dropoff, dropoff_stops, walk_to_own=True, avoid=request.pickup
                        ),
                    )
                ],
            )
            for row, request, pickup_stops, dropoff_stops in fresh:
                walk_limit = walk_limit_seconds(request.max_walk_minutes)
                pickups = stop_options(
                    request.pickup,
                    pickup_stops,
                    walking_provider,
                    walk_limit,
                    walk_to_own=False,
                    avoid=request.dropoff,
                    walks=walks,
                )
                dropoffs = stop_options(
                    request.dropoff,
                    dropoff_stops,
                    walking_provider,
                    walk_limit,
                    walk_to_own=True,
                    avoid=request.pickup,
                    walks=walks,
                )
                side = (
                    _local_side(baseline_route.geometry.coordinates, request.pickup)
                    if simple_line
                    else 0
                )
                candidates.append(
                    Candidate(request, row[5], row[6], radius, pickups, dropoffs, side)
                )
            plan = plan_group(
                trip,
                baseline,
                candidates,
                provider,
                settings.matching_max_extra_distance_m,
                settings.matching_time_window_minutes,
                fixed=fixed,
            )
            planned_seats = sum(ride.candidate.request.requested_seats for ride in plan.rides)
            if (
                not plan.fixed_ok
                or planned_seats >= trip.offered_seats
                or radius == CORRIDORS_M[-1]
            ):
                break
    except RoutingUnavailable:
        return PassengerPlan("router_unavailable", baseline, baseline_route, held)
    if not plan.fixed_ok:
        # The passengers holding seats themselves no longer fit (e.g. after a road data
        # update); do not certify any route or propose anyone else.
        return PassengerPlan("confirmed_route_infeasible", baseline, baseline_route, held, plan)
    return PassengerPlan(None, baseline, baseline_route, held, plan)


def new_rides(result: PassengerPlan):
    """Planned rides of passengers not yet holding seats on the trip."""
    held_ids = {ride.id for ride in result.held}
    return [ride for ride in result.plan.rides if ride.candidate.request.id not in held_ids]


def find_passengers(
    db: Session,
    trip_id: uuid.UUID,
    driver_id: uuid.UUID,
    provider: RoutingProvider | None,
    walking_provider: RoutingProvider | None,
    limit: int,
    offset: int,
) -> PassengerMatchResponse:
    trip = get_trip(db, trip_id, driver_id)
    now = datetime.now(UTC)
    if trip.status != TripStatus.ACTIVE or trip.departure_at <= now:
        raise HTTPException(status.HTTP_409_CONFLICT, "Trip is not available")
    settings = get_settings()
    result = plan_passengers(db, trip, provider, walking_provider, limit, offset)
    if result.reason is not None:
        return PassengerMatchResponse(
            quality="preliminary",
            reason=result.reason,
            items=[],
            baseline_route=result.baseline_route,
            max_extra_distance_m=None
            if result.baseline_route is None
            else settings.matching_max_extra_distance_m,
            confirmed_count=len(result.held),
            limit=limit,
            offset=offset,
        )
    plan, baseline = result.plan, result.baseline
    line_geography = cast(
        func.ST_GeomFromGeoJSON(json.dumps(result.baseline_route.geometry.model_dump())),
        Geography(geometry_type="LINESTRING", srid=4326),
    )
    corridor_500, corridor_1000 = (
        json.loads(
            db.scalar(
                select(func.ST_AsGeoJSON(cast(func.ST_Buffer(line_geography, meters), Geometry)))
            )
        )
        for meters in (500, 1000)
    )
    final_route = road_route(plan.route)
    active_bookings = {
        passenger_id: BookingRef(id=booking_id, status=booking_status, initiated_by=initiator)
        for booking_id, passenger_id, booking_status, initiator in db.execute(
            select(Booking.id, Booking.passenger_id, Booking.status, Booking.initiated_by).where(
                Booking.trip_id == trip.id, Booking.status.in_(ACTIVE_BOOKING)
            )
        )
    }
    items = []
    for ride in new_rides(result):
        request = ride.candidate.request
        pickup_eta = trip.departure_at + timedelta(seconds=ride.pickup_eta_seconds)
        items.append(
            PassengerMatch(
                request=request,
                pickup_distance_m=ride.candidate.pickup_distance_m,
                dropoff_distance_m=ride.candidate.dropoff_distance_m,
                quality="road_checked",
                detour_minutes=max(0.0, (plan.route.duration_s - baseline.duration_s) / 60),
                detour_distance_m=max(0.0, plan.route.distance_m - baseline.distance_m),
                pickup_eta_at=pickup_eta,
                pickup_time_difference_minutes=None
                if request.desired_departure_at is None
                else abs((pickup_eta - request.desired_departure_at).total_seconds()) / 60,
                driver_route=result.baseline_route,
                shared_route=final_route,
                selected_pickup=ride.pickup.point,
                pickup_walking_minutes=ride.pickup.walking_seconds / 60,
                selected_dropoff=ride.dropoff.point,
                walking_minutes=ride.dropoff.walking_seconds / 60,
                corridor_m=ride.candidate.corridor_m,
                booking=active_bookings.get(request.passenger_id),
            )
        )
    return PassengerMatchResponse(
        quality="road_checked",
        items=items,
        limit=limit,
        offset=offset,
        baseline_route=result.baseline_route,
        final_route=final_route,
        corridor_500=corridor_500,
        corridor_1000=corridor_1000,
        assigned_count=len(items),
        confirmed_count=len(result.held),
        rejected=plan.rejected,
        max_extra_distance_m=settings.matching_max_extra_distance_m,
    )
