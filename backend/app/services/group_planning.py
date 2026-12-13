"""Bounded insertion planner for a single driver's road-checked passenger proposal.

The proposal is read-only: accepting a booking still uses the booking workflow.
Passengers the driver has already accepted are passed as ``fixed`` and must all stay
in the route; new candidates are inserted around them.

Each passenger may have several pickup and dropoff options: their own point, or a
virtual stop on the driver's route they walk to or from (ADR 0009). Options are
compared by ``stop_cost``: a minute of the driver's detour weighs as two minutes of
the passenger's walk.

With a router that has a travel matrix (ADR 0011), every insertion is first estimated
from the matrix: its legs are a lower bound of the real route, so an insertion that
overruns the detour or arrives too late there is dropped without a request. The rest
are road-checked cheapest estimate first, and only until no estimate can beat the
best checked route. Without a matrix every insertion is road-checked.
"""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from app.schemas.passenger_request import PassengerRequestResponse
from app.schemas.trip import Point, TripResponse
from app.services.routing import (
    RouteMetrics,
    RoutingProvider,
    RoutingUnavailable,
    TravelMatrix,
    has_table,
    point_key,
    road_route,
)

# One minute of the driver's detour costs as much as this many minutes of walking.
DETOUR_WEIGHT = 2
# Corridors around the driver's route, in metres, where passengers are looked for. A
# pickup farther than the outer one costs over 2 km of extra driving, the default
# MATCHING_MAX_EXTRA_DISTANCE_M, to reach and to leave (ADR 0011).
CORRIDORS_M = (500, 1000)
# Rounding slack when a matrix estimate stands in for a lower bound of a route.
BOUND_SLACK_SECONDS = 2.0
# With a matrix: road checks per insertion step once one insertion has passed.
STEP_ROUTE_CHECKS = 8
# With a matrix: road checks per insertion step while none has passed yet.
FUTILE_STEP_ROUTE_CHECKS = 24


def stop_cost(detour_seconds: float, walking_seconds: float) -> int:
    """Cost of a choice of stops in whole seconds (ADR 0009).

    On equal cost callers prefer the option where the car drives less, so the driver
    does not leave the main road to save the passenger the same walk.
    """
    return round(DETOUR_WEIGHT * detour_seconds + walking_seconds)


@dataclass(frozen=True)
class StopOption:
    """Where the car stops for a passenger, and how long the passenger walks there."""

    point: Point
    walking_seconds: float


@dataclass(frozen=True)
class BookedRide:
    """A passenger already accepted for the trip; their stops are not optional."""

    id: UUID
    pickup: Point
    dropoff: Point
    requested_seats: int
    # Known only when the booking answers a passenger request.
    desired_departure_at: datetime | None = None


@dataclass(frozen=True)
class Candidate:
    request: PassengerRequestResponse | BookedRide
    pickup_distance_m: float
    dropoff_distance_m: float
    corridor_m: Literal[500, 1000] | None
    pickups: tuple[StopOption, ...]
    dropoffs: tuple[StopOption, ...]
    side: int = 0  # -1/1 only when the baseline has an unambiguous local direction.


def fixed_candidate(ride: BookedRide) -> Candidate:
    """An accepted passenger keeps the stops of their booking."""
    return Candidate(
        ride,
        0.0,
        0.0,
        None,
        (StopOption(ride.pickup, 0.0),),
        (StopOption(ride.dropoff, 0.0),),
    )


@dataclass(frozen=True)
class Stop:
    request_id: UUID
    kind: Literal["pickup", "dropoff"]
    point: Point


@dataclass(frozen=True)
class PlannedRide:
    candidate: Candidate
    pickup: StopOption
    dropoff: StopOption
    # When the car reaches the pickup stop, from the trip's departure.
    pickup_eta_seconds: float


@dataclass(frozen=True)
class GroupPlan:
    stops: tuple[Stop, ...]
    rides: tuple[PlannedRide, ...]
    route: RouteMetrics
    rejected: dict[str, int]
    # False when an already accepted passenger no longer fits the trip's limits.
    fixed_ok: bool = True


class _Legs:
    """Matrix legs between the trip's ends and every stop option of the plan."""

    def __init__(self, provider: RoutingProvider, trip: TripResponse, points: list[Point]):
        unique = {point_key(point): point for point in (trip.origin, trip.destination, *points)}
        self.points = list(unique.values())
        self.index = {key: position for position, key in enumerate(unique)}
        self.matrix: TravelMatrix = provider.table(self.points, self.points)
        self.origin = self.index[point_key(trip.origin)]
        self.destination = self.index[point_key(trip.destination)]

    def duration(self, a: int, b: int) -> float | None:
        return self.matrix.durations[a][b]


def _estimate(
    trip: TripResponse,
    stops: tuple[Stop, ...],
    requests: dict[UUID, Candidate],
    baseline: RouteMetrics,
    legs: _Legs,
    window_minutes: float,
) -> float | None:
    """A lower bound of the route's duration through ``stops``, or ``None`` when even
    that bound overruns the detour, a pickup is surely too late, or seats run out.

    Lengths are not bounded by the matrix: the distance limit waits for the route.
    """
    limit = baseline.duration_s + trip.max_detour_minutes * 60 + BOUND_SLACK_SECONDS
    positions = (
        legs.origin,
        *(legs.index[point_key(stop.point)] for stop in stops),
        legs.destination,
    )
    elapsed = 0.0
    occupied = 0
    picked: set[UUID] = set()
    for number, stop in enumerate(stops):
        leg = legs.duration(positions[number], positions[number + 1])
        if leg is None:
            return None
        elapsed += leg
        if elapsed > limit:
            return None
        candidate = requests[stop.request_id]
        if stop.kind == "pickup":
            picked.add(stop.request_id)
            occupied += candidate.request.requested_seats
            if occupied > trip.offered_seats:
                return None
            desired = candidate.request.desired_departure_at
            # The car is there no earlier than this; too early may still fit.
            earliest = trip.departure_at + timedelta(seconds=elapsed - BOUND_SLACK_SECONDS)
            if desired is not None and (earliest - desired).total_seconds() > window_minutes * 60:
                return None
        else:
            if stop.request_id not in picked:
                return None
            occupied -= candidate.request.requested_seats
    last = legs.duration(positions[-2], positions[-1])
    if last is None or elapsed + last > limit:
        return None
    return elapsed + last


def _evaluate(
    trip: TripResponse,
    stops: tuple[Stop, ...],
    requests: dict[UUID, Candidate],
    baseline: RouteMetrics,
    provider: RoutingProvider,
    max_extra_distance_m: float,
    window_minutes: float,
) -> tuple[RouteMetrics, dict[UUID, float]] | None:
    points = (trip.origin, *(stop.point for stop in stops), trip.destination)
    route = provider.route(points)
    if route is None:
        return None
    road_route(route)
    if len(route.legs) != len(points) - 1:
        raise RoutingUnavailable
    if route.duration_s > baseline.duration_s + trip.max_detour_minutes * 60 + 0.01:
        return None
    if route.distance_m > baseline.distance_m + max_extra_distance_m + 0.01:
        return None

    occupied = 0
    pickup_times: dict[UUID, float] = {}
    elapsed = 0.0
    for index, stop in enumerate(stops):
        elapsed += route.legs[index].duration_s
        candidate = requests[stop.request_id]
        if stop.kind == "pickup":
            if stop.request_id in pickup_times:
                return None
            pickup_times[stop.request_id] = elapsed
            occupied += candidate.request.requested_seats
            if occupied > trip.offered_seats:
                return None
            eta = trip.departure_at + timedelta(seconds=elapsed)
            desired = candidate.request.desired_departure_at
            if desired is not None and abs((eta - desired).total_seconds()) > window_minutes * 60:
                return None
        else:
            if stop.request_id not in pickup_times:
                return None
            occupied -= candidate.request.requested_seats
            if occupied < 0:
                return None
    if occupied != 0 or len(pickup_times) != len(requests):
        return None
    return route, pickup_times


class _GreedyInsertion:
    """Mutable search state shared by the fixed and the optional insertion phases."""

    def __init__(
        self,
        trip: TripResponse,
        baseline: RouteMetrics,
        provider: RoutingProvider,
        max_extra_distance_m: float,
        window_minutes: float,
        max_route_checks: int,
        legs: _Legs | None,
    ) -> None:
        self.trip = trip
        self.baseline = baseline
        self.provider = provider
        self.max_extra_distance_m = max_extra_distance_m
        self.window_minutes = window_minutes
        self.max_route_checks = max_route_checks
        self.legs = legs
        self.stops: tuple[Stop, ...] = ()
        self.rides: dict[UUID, PlannedRide] = {}
        self.route = baseline
        self.checks = 0

    def _insertions(
        self, candidate: Candidate
    ) -> Iterator[tuple[StopOption, StopOption, tuple[Stop, ...]]]:
        request_id = candidate.request.id
        for pickup in candidate.pickups:
            for dropoff in candidate.dropoffs:
                if pickup.point == dropoff.point:
                    continue
                for pickup_index in range(len(self.stops) + 1):
                    for dropoff_index in range(pickup_index + 1, len(self.stops) + 2):
                        new_stops = list(self.stops)
                        new_stops.insert(pickup_index, Stop(request_id, "pickup", pickup.point))
                        new_stops.insert(dropoff_index, Stop(request_id, "dropoff", dropoff.point))
                        yield pickup, dropoff, tuple(new_stops)

    def _options(self, remaining: list[Candidate]) -> list[tuple]:
        """Every insertion of every remaining candidate, in the order to road-check them.

        With a matrix: only insertions whose estimate fits, cheapest estimate first,
        each with a lower bound of its ``stop_cost``. Without one: all, unbounded.
        """
        options = []
        for candidate in remaining:
            requested = {
                **{key: ride.candidate for key, ride in self.rides.items()},
                candidate.request.id: candidate,
            }
            for pickup, dropoff, new_stops in self._insertions(candidate):
                bound = None
                if self.legs is not None:
                    estimate = _estimate(
                        self.trip,
                        new_stops,
                        requested,
                        self.baseline,
                        self.legs,
                        self.window_minutes,
                    )
                    if estimate is None:
                        continue
                    bound = stop_cost(
                        estimate - BOUND_SLACK_SECONDS - self.route.duration_s,
                        pickup.walking_seconds + dropoff.walking_seconds,
                    )
                options.append(
                    (bound, len(options), candidate, requested, pickup, dropoff, new_stops)
                )
        if self.legs is not None:
            options.sort(key=lambda option: option[:2])
        return options

    def insert(self, pool: Sequence[Candidate]) -> tuple[list[Candidate], str | None]:
        """Insert candidates one by one, the cheapest by ``stop_cost`` first.

        The cost is the growth of the whole current route plus the candidate's walks;
        on equal cost the shorter car route wins, i.e. walking rather than a detour.

        Returns the candidates left out and the reason they were left out.
        """
        remaining = list(pool)
        while remaining:
            best = None
            step_checks = 0
            for bound, _, candidate, requested, pickup, dropoff, new_stops in self._options(
                remaining
            ):
                if self.checks >= self.max_route_checks:
                    break
                if bound is not None and (
                    # No later estimate can beat the best road-checked insertion.
                    (best is not None and (bound > best[0][0] or step_checks >= STEP_ROUTE_CHECKS))
                    # The best estimates keep failing on the road: the rest is unlikely to fit.
                    or step_checks >= FUTILE_STEP_ROUTE_CHECKS
                ):
                    break
                self.checks += 1
                step_checks += 1
                evaluated = _evaluate(
                    self.trip,
                    new_stops,
                    requested,
                    self.baseline,
                    self.provider,
                    self.max_extra_distance_m,
                    self.window_minutes,
                )
                if evaluated is None:
                    continue
                possible_route, pickup_times = evaluated
                cost = stop_cost(
                    possible_route.duration_s - self.route.duration_s,
                    pickup.walking_seconds + dropoff.walking_seconds,
                )
                # Side is a *last* tiebreaker, never a hard exclusion.
                rank = (
                    cost,
                    possible_route.duration_s,
                    possible_route.distance_m,
                    -int(
                        candidate.side != 0
                        and any(
                            ride.candidate.side == candidate.side for ride in self.rides.values()
                        )
                    ),
                    str(candidate.request.id),
                )
                if best is None or rank < best[0]:
                    best = (
                        rank,
                        candidate,
                        pickup,
                        dropoff,
                        new_stops,
                        possible_route,
                        pickup_times,
                    )
            if best is None:
                return remaining, "constraints_or_no_route"
            _, selected, pickup, dropoff, self.stops, self.route, pickup_times = best
            self.rides[selected.request.id] = PlannedRide(selected, pickup, dropoff, 0.0)
            # Re-evaluate every passenger's ETA on the final insertion route.
            for request_id, ride in tuple(self.rides.items()):
                self.rides[request_id] = replace(ride, pickup_eta_seconds=pickup_times[request_id])
            remaining = [c for c in remaining if c.request.id != selected.request.id]
            if self.checks >= self.max_route_checks and remaining:
                return remaining, "search_budget"
        return [], None


def plan_group(
    trip: TripResponse,
    baseline: RouteMetrics,
    candidates: list[Candidate],
    provider: RoutingProvider,
    max_extra_distance_m: float,
    window_minutes: float,
    reserved_ids: set[UUID] | None = None,
    max_route_checks: int = 400,
    fixed: Sequence[Candidate] = (),
) -> GroupPlan:
    """Greedy best-insertion search, always checking the *whole* current car route.

    ``fixed`` passengers are inserted first and must all fit; otherwise the plan is
    returned with ``fixed_ok=False`` and no optional candidates.
    Search budget bounds latency; it does not claim a globally optimal assignment.
    ``max_route_checks`` counts road route requests; matrix estimates are free.
    A provider failure invalidates the proposal rather than certifying a partial route.
    """
    road_route(baseline)
    legs = None
    if has_table(provider):
        points = [
            option.point
            for candidate in (*fixed, *candidates)
            for option in (*candidate.pickups, *candidate.dropoffs)
        ]
        legs = _Legs(provider, trip, points)
    search = _GreedyInsertion(
        trip, baseline, provider, max_extra_distance_m, window_minutes, max_route_checks, legs
    )
    if fixed:
        left_out, _ = search.insert(fixed)
        if left_out:
            return GroupPlan(
                search.stops,
                tuple(search.rides.values()),
                search.route,
                {"fixed_infeasible": len(left_out)},
                fixed_ok=False,
            )
    rejected: dict[str, int] = {}
    excluded = (reserved_ids or set()) | {candidate.request.id for candidate in fixed}
    remaining = [c for c in candidates if c.request.id not in excluded]
    if len(remaining) != len(candidates):
        rejected["already_assigned"] = len(candidates) - len(remaining)
    left_out, reason = search.insert(remaining)
    if left_out and reason is not None:
        rejected[reason] = len(left_out)
    return GroupPlan(search.stops, tuple(search.rides.values()), search.route, rejected)
