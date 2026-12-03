"""Bounded insertion planner for a single driver's road-checked passenger proposal.

The proposal is read-only: accepting a booking still uses the booking workflow.
Passengers the driver has already accepted are passed as ``fixed`` and must all stay
in the route; new candidates are inserted around them.
"""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from app.schemas.passenger_request import PassengerRequestResponse
from app.schemas.trip import Point, TripResponse
from app.services.routing import RouteMetrics, RoutingProvider, RoutingUnavailable, road_route


@dataclass(frozen=True)
class DropoffOption:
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
    dropoffs: tuple[DropoffOption, ...]
    side: int = 0  # -1/1 only when the baseline has an unambiguous local direction.


def fixed_candidate(ride: BookedRide) -> Candidate:
    return Candidate(ride, 0.0, 0.0, None, (DropoffOption(ride.dropoff, 0.0),))


@dataclass(frozen=True)
class Stop:
    request_id: UUID
    kind: Literal["pickup", "dropoff"]
    point: Point


@dataclass(frozen=True)
class PlannedRide:
    candidate: Candidate
    dropoff: DropoffOption
    pickup_eta_seconds: float


@dataclass(frozen=True)
class GroupPlan:
    stops: tuple[Stop, ...]
    rides: tuple[PlannedRide, ...]
    route: RouteMetrics
    rejected: dict[str, int]
    # False when an already accepted passenger no longer fits the trip's limits.
    fixed_ok: bool = True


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
    ) -> None:
        self.trip = trip
        self.baseline = baseline
        self.provider = provider
        self.max_extra_distance_m = max_extra_distance_m
        self.window_minutes = window_minutes
        self.max_route_checks = max_route_checks
        self.stops: tuple[Stop, ...] = ()
        self.rides: dict[UUID, PlannedRide] = {}
        self.route = baseline
        self.checks = 0

    def _insertions(self, candidate: Candidate) -> Iterator[tuple[DropoffOption, tuple[Stop, ...]]]:
        for option in candidate.dropoffs:
            for pickup_index in range(len(self.stops) + 1):
                for dropoff_index in range(pickup_index + 1, len(self.stops) + 2):
                    new_stops = list(self.stops)
                    new_stops.insert(
                        pickup_index, Stop(candidate.request.id, "pickup", candidate.request.pickup)
                    )
                    new_stops.insert(
                        dropoff_index, Stop(candidate.request.id, "dropoff", option.point)
                    )
                    yield option, tuple(new_stops)

    def insert(self, pool: Sequence[Candidate]) -> tuple[list[Candidate], str | None]:
        """Insert candidates one by one, cheapest whole route first.

        Returns the candidates left out and the reason they were left out.
        """
        remaining = list(pool)
        while remaining:
            best = None
            for candidate in remaining:
                requested = {
                    **{key: ride.candidate for key, ride in self.rides.items()},
                    candidate.request.id: candidate,
                }
                for option, new_stops in self._insertions(candidate):
                    if self.checks >= self.max_route_checks:
                        break
                    self.checks += 1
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
                    # Side is a *last* tiebreaker, never a hard exclusion.
                    rank = (
                        possible_route.duration_s,
                        possible_route.distance_m,
                        -int(
                            candidate.side != 0
                            and any(
                                ride.candidate.side == candidate.side
                                for ride in self.rides.values()
                            )
                        ),
                        str(candidate.request.id),
                    )
                    if best is None or rank < best[0]:
                        best = (rank, candidate, option, new_stops, possible_route, pickup_times)
                if self.checks >= self.max_route_checks:
                    break
            if best is None:
                return remaining, "constraints_or_no_route"
            _, selected, option, self.stops, self.route, pickup_times = best
            self.rides[selected.request.id] = PlannedRide(
                selected, option, pickup_times[selected.request.id]
            )
            # Re-evaluate existing passengers' ETA on the final insertion route.
            for request_id, ride in tuple(self.rides.items()):
                self.rides[request_id] = PlannedRide(
                    ride.candidate, ride.dropoff, pickup_times[request_id]
                )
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
    A provider failure invalidates the proposal rather than certifying a partial route.
    """
    road_route(baseline)
    search = _GreedyInsertion(
        trip, baseline, provider, max_extra_distance_m, window_minutes, max_route_checks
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
