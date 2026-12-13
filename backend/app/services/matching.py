import math
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from geoalchemy2 import Geography, Geometry
from sqlalchemy import and_, case, cast, func, or_, true
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.trip import Trip, TripStatus
from app.schemas.trip import (
    Point,
    TripResponse,
    TripSearchMatch,
    TripSearchRequest,
    TripSearchResponse,
)
from app.services.group_planning import BOUND_SLACK_SECONDS, CORRIDORS_M, StopOption, stop_cost
from app.services.hubs import resolve_end
from app.services.routing import (
    RouteAssessment,
    RoutingProvider,
    RoutingUnavailable,
    assess_route,
    has_table,
    point_key,
    road_route,
)
from app.services.trip_plan import held_seats
from app.services.trips import serialize_trip, trip_projection
from app.services.virtual_stops import (
    closest_on_line,
    nearest_on_route,
    stop_options,
    walk_limit_seconds,
    walk_times,
)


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


def _point_geometry(point: Point):
    return func.ST_SetSRID(func.ST_MakePoint(point.longitude, point.latitude), 4326)


def route_conditions(pickup: Point, dropoff: Point):
    """The trip's stored route passes both points within the outer corridor, the
    pickup first (ADR 0011). On a self-crossing route the order is ambiguous and
    only the distances count. Not a proof of a ride: the road check decides.
    """
    line = cast(Trip.route, Geometry(geometry_type="LINESTRING", srid=4326))
    corridor = CORRIDORS_M[-1]
    return and_(
        Trip.route.is_not(None),
        func.ST_DWithin(Trip.route, geography_point(pickup), corridor),
        func.ST_DWithin(Trip.route, geography_point(dropoff), corridor),
        or_(
            ~func.ST_IsSimple(line),
            func.ST_LineLocatePoint(line, _point_geometry(pickup))
            <= func.ST_LineLocatePoint(line, _point_geometry(dropoff)),
        ),
    )


def _estimates(
    trips: list[TripResponse],
    nearest: list[Point | None],
    pickup: Point,
    dropoff: Point,
    provider: RoutingProvider,
    walking_provider: RoutingProvider | None,
    walk_limit: float,
    desired_departure_at: datetime | None,
    window_minutes: float,
) -> list[tuple[int, StopOption | None] | None]:
    """Matrix estimates of each trip for the passenger (ADR 0011).

    Per trip: ``None`` if even the lower bound of the detour overruns the trip's
    limit, or the car surely comes too late, at the own pickup and at the virtual
    stop; otherwise the lower bound of the best ``stop_cost`` and the virtual stop
    within walking reach, if any. Lengths are left to the road check.
    """
    walks = {}
    if walking_provider is not None and walk_limit > 0:
        avoid = {point_key(pickup), point_key(dropoff)}
        try:
            walks = walk_times(
                walking_provider,
                [(pickup, stop) for stop in nearest if stop and point_key(stop) not in avoid],
            )
        except RoutingUnavailable:
            # As in _PickupChooser: without the foot router only the own pickup is left.
            walks = {}
    points = {
        point_key(point): point
        for trip, stop in zip(trips, nearest, strict=True)
        for point in (trip.origin, trip.destination, *((stop,) if stop else ()))
    }
    points.update({point_key(pickup): pickup, point_key(dropoff): dropoff})
    index = {key: position for position, key in enumerate(points)}
    durations = provider.table(list(points.values()), list(points.values())).durations

    def leg(a: Point, b: Point) -> float | None:
        return durations[index[point_key(a)]][index[point_key(b)]]

    estimates: list[tuple[int, StopOption | None] | None] = []
    for trip, stop in zip(trips, nearest, strict=True):
        walk = walks.get((point_key(pickup), point_key(stop))) if stop else None
        virtual = None if walk is None or walk > walk_limit else StopOption(stop, walk)
        baseline = leg(trip.origin, trip.destination)
        best = None
        for option in (StopOption(pickup, 0.0), *((virtual,) if virtual else ())):
            parts = (leg(trip.origin, option.point), leg(option.point, dropoff))
            last = leg(dropoff, trip.destination)
            if baseline is None or last is None or None in parts:
                continue
            detour = sum(parts) + last - baseline - BOUND_SLACK_SECONDS
            if detour > trip.max_detour_minutes * 60:
                continue
            earliest = trip.departure_at + timedelta(seconds=parts[0] - BOUND_SLACK_SECONDS)
            if (
                desired_departure_at is not None
                and (earliest - desired_departure_at).total_seconds() > window_minutes * 60
            ):
                continue
            cost = stop_cost(max(0.0, detour), option.walking_seconds)
            best = cost if best is None else min(best, cost)
        estimates.append(None if best is None else (best, virtual))
    return estimates


class _PickupChooser:
    """Road-checks one passenger's ride against trips, picking up at their own point
    or at a virtual stop on the driver's route they walk to (ADR 0009).

    A car router failure propagates as ``RoutingUnavailable``; a foot router failure
    only turns virtual stops off for the rest of the search.
    """

    def __init__(
        self,
        db: Session,
        provider: RoutingProvider,
        walking_provider: RoutingProvider | None,
        pickup: Point,
        dropoff: Point,
        walk_limit_seconds: float,
    ) -> None:
        self.db = db
        self.provider = provider
        self.walking_provider = walking_provider if walk_limit_seconds > 0 else None
        self.pickup = pickup
        self.dropoff = dropoff
        self.walk_limit_seconds = walk_limit_seconds

    def choose(
        self, trip: TripResponse, virtual: StopOption | None = None, *, known: bool = False
    ) -> tuple[RouteAssessment, StopOption] | None:
        """The cheapest compatible pickup by ``stop_cost``, or ``None`` if none fits.

        ``known``: the virtual stop and its walk are already known (``virtual``, or
        ``None`` for none) from the stored route and the foot matrix.
        """
        baseline = self.provider.route((trip.origin, trip.destination))
        if baseline is None:
            return None
        best = None

        def consider(stop: StopOption) -> None:
            nonlocal best
            assessment = assess_route(
                self.provider,
                trip.origin,
                trip.destination,
                stop.point,
                self.dropoff,
                trip.max_detour_minutes,
                baseline=baseline,
            )
            if not assessment.compatible:
                return
            if assessment.via is None:
                raise RoutingUnavailable
            # Equal cost: the shorter car route, i.e. walking rather than a detour.
            rank = (
                stop_cost(assessment.via.duration_s - baseline.duration_s, stop.walking_seconds),
                assessment.via.duration_s,
            )
            if best is None or rank < best[0]:
                best = (rank, assessment, stop)

        consider(StopOption(self.pickup, 0.0))
        # A pickup without detour cannot be beaten by any walk.
        if known:
            if virtual is not None and (
                best is None or stop_cost(0, virtual.walking_seconds) <= best[0][0]
            ):
                consider(virtual)
        elif self.walking_provider is not None and (best is None or best[0][0] > 0):
            nearest = nearest_on_route(self.db, road_route(baseline).geometry, self.pickup)
            try:
                options = stop_options(
                    self.pickup,
                    (nearest,),
                    self.walking_provider,
                    self.walk_limit_seconds,
                    walk_to_own=False,
                    avoid=self.dropoff,
                )
            except RoutingUnavailable:
                self.walking_provider = None
                options = ()
            for stop in options[1:]:
                # Even without any detour this walk costs more than the best so far.
                if best is None or stop_cost(0, stop.walking_seconds) <= best[0][0]:
                    consider(stop)
        return None if best is None else (best[1], best[2])


def search_trips(
    db: Session,
    user_id: uuid.UUID,
    data: TripSearchRequest,
    limit: int,
    offset: int,
    provider: RoutingProvider | None,
    walking_provider: RoutingProvider | None = None,
) -> TripSearchResponse:
    """Trips a passenger can join, in two time modes (ADR 0008).

    To a hub the passenger names a deadline: only trips to that hub arriving by it,
    and at most ``MATCHING_ARRIVAL_WINDOW_MINUTES`` earlier, qualify. Otherwise the
    driver's departure and the road-checked pickup time must be within the window
    of the desired pickup time; trips leaving the passenger's pickup hub come first.
    Road-checked trips may pick the passenger up at a virtual stop (ADR 0009); a hub
    pickup is never moved.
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
    on_route = route_conditions(pickup_point, dropoff_point)
    # A stored route tells more than the ends: a trip passing by fits, one far off
    # does not. A trip still without a route is judged by its ends (ADR 0011).
    compatible = or_(on_route, and_(*preliminary_route_conditions(pickup_point, dropoff_point)))
    geographic = or_(
        on_route,
        and_(Trip.route.is_(None), compatible if provider is None else true()),
    )
    nearest_stop = closest_on_line(
        cast(Trip.route, Geometry(geometry_type="LINESTRING", srid=4326)),
        _point_geometry(pickup_point),
    )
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
            .add_columns(
                pickup_distance,
                dropoff_distance,
                time_difference,
                compatible,
                func.ST_X(nearest_stop),
                func.ST_Y(nearest_stop),
            )
            .where(
                Trip.status == TripStatus.ACTIVE,
                Trip.driver_id != user_id,
                Trip.departure_at > now,
                *time_conditions,
                Trip.offered_seats - held_seats() >= data.requested_seats,
                geographic,
            )
            .order_by(*ordering, pickup_distance + dropoff_distance, Trip.id)
            .limit(limit)
            .offset(offset)
        )
    )
    # A hub pickup is never moved (ADR 0009).
    walking = None if data.pickup_hub_id is not None else walking_provider
    walk_limit = walk_limit_seconds(data.max_walk_minutes)
    chooser = (
        None
        if provider is None
        else _PickupChooser(db, provider, walking, pickup_point, dropoff_point, walk_limit)
    )
    budget = settings.routing_max_checks_per_search
    # Without a matrix the first trips of the page are road-checked, as they come.
    to_check: dict[int, tuple[StopOption | None, bool]] = {
        index: (None, False) for index in range(min(budget, len(rows)))
    }
    ruled_out: set[int] = set()
    if chooser is not None and has_table(provider) and rows:
        try:
            estimates = _estimates(
                [serialize_trip(row[:5]) for row in rows],
                [
                    None if row[9] is None else Point(longitude=row[9], latitude=row[10])
                    for row in rows
                ],
                pickup_point,
                dropoff_point,
                provider,
                walking,
                walk_limit,
                None if to_hub else data.desired_departure_at,
                settings.matching_time_window_minutes,
            )
        except RoutingUnavailable:
            chooser = None
        else:
            # The road checks go to the trips with the best estimates; trips the
            # matrix rules out are left out without one. A trip without a stored
            # route has no virtual stop in its estimate: the road check looks for
            # one, so unless the passenger cannot walk it is only ranked last.
            def stored(index: int) -> bool:
                return rows[index][9] is not None

            may_walk = walking is not None and walk_limit > 0
            ruled_out = {
                index
                for index, estimate in enumerate(estimates)
                if estimate is None and (stored(index) or not may_walk)
            }
            ranked = sorted(
                (math.inf, index, None) if estimate is None else (estimate[0], index, estimate[1])
                for index, estimate in enumerate(estimates)
                if index not in ruled_out
            )
            to_check = {index: (virtual, stored(index)) for _, index, virtual in ranked[:budget]}
    items = []
    checked_count = len(ruled_out)
    for index, row in enumerate(rows):
        if index in ruled_out:
            continue
        match = TripSearchMatch(
            trip=serialize_trip(row[:5]),
            pickup_distance_m=row[5],
            dropoff_distance_m=row[6],
            departure_difference_minutes=None if to_hub else float(row[7]),
            arrival_difference_minutes=float(row[7]) if to_hub else None,
        )
        if chooser is not None and index in to_check:
            try:
                virtual, known = to_check[index]
                chosen = chooser.choose(match.trip, virtual, known=known)
                if chosen is None:
                    checked_count += 1
                    continue
                assessment, pickup_stop = chosen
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
                chooser = None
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
                match.selected_pickup = pickup_stop.point
                match.pickup_walking_minutes = pickup_stop.walking_seconds / 60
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
