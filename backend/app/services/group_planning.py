"""Bounded insertion planner for a single driver's road-checked passenger proposal.

The proposal is read-only: accepting a booking still uses the booking workflow.
"""

from dataclasses import dataclass
from datetime import timedelta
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
class Candidate:
    request: PassengerRequestResponse
    pickup_distance_m: float
    dropoff_distance_m: float
    corridor_m: Literal[500, 1000]
    dropoffs: tuple[DropoffOption, ...]
    side: int = 0  # -1/1 only when the baseline has an unambiguous local direction.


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
            if (
                abs((eta - candidate.request.desired_departure_at).total_seconds())
                > window_minutes * 60
            ):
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


def plan_group(
    trip: TripResponse,
    baseline: RouteMetrics,
    candidates: list[Candidate],
    provider: RoutingProvider,
    max_extra_distance_m: float,
    window_minutes: float,
    reserved_ids: set[UUID] | None = None,
    max_route_checks: int = 400,
) -> GroupPlan:
    """Greedy best-insertion search, always checking the *whole* current car route.

    Search budget bounds latency; it does not claim a globally optimal assignment.
    A provider failure invalidates the proposal rather than certifying a partial route.
    """
    road_route(baseline)
    stops: tuple[Stop, ...] = ()
    rides: dict[UUID, PlannedRide] = {}
    route = baseline
    rejected: dict[str, int] = {}
    remaining = [c for c in candidates if c.request.id not in (reserved_ids or set())]
    if len(remaining) != len(candidates):
        rejected["already_assigned"] = len(candidates) - len(remaining)
    checks = 0
    while remaining:
        best: (
            tuple[
                tuple[float, float, int, str],
                Candidate,
                DropoffOption,
                tuple[Stop, ...],
                RouteMetrics,
                dict[UUID, float],
            ]
            | None
        ) = None
        for candidate in remaining:
            for option in candidate.dropoffs:
                for pickup_index in range(len(stops) + 1):
                    for dropoff_index in range(pickup_index + 1, len(stops) + 2):
                        if checks >= max_route_checks:
                            break
                        new_stops = list(stops)
                        new_stops.insert(
                            pickup_index,
                            Stop(candidate.request.id, "pickup", candidate.request.pickup),
                        )
                        new_stops.insert(
                            dropoff_index, Stop(candidate.request.id, "dropoff", option.point)
                        )
                        checks += 1
                        requested = {
                            **{key: ride.candidate for key, ride in rides.items()},
                            candidate.request.id: candidate,
                        }
                        evaluated = _evaluate(
                            trip,
                            tuple(new_stops),
                            requested,
                            baseline,
                            provider,
                            max_extra_distance_m,
                            window_minutes,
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
                                    ride.candidate.side == candidate.side for ride in rides.values()
                                )
                            ),
                            str(candidate.request.id),
                        )
                        if best is None or rank < best[0]:
                            best = (
                                rank,
                                candidate,
                                option,
                                tuple(new_stops),
                                possible_route,
                                pickup_times,
                            )
                    if checks >= max_route_checks:
                        break
                if checks >= max_route_checks:
                    break
            if checks >= max_route_checks:
                break
        if best is None:
            rejected["constraints_or_no_route"] = len(remaining)
            break
        _, selected, option, stops, route, pickup_times = best
        rides[selected.request.id] = PlannedRide(
            selected, option, pickup_times[selected.request.id]
        )
        # Re-evaluate existing passengers' ETA on the final insertion route.
        for request_id, ride in tuple(rides.items()):
            rides[request_id] = PlannedRide(ride.candidate, ride.dropoff, pickup_times[request_id])
        remaining = [
            candidate for candidate in remaining if candidate.request.id != selected.request.id
        ]
        if checks >= max_route_checks and remaining:
            rejected["search_budget"] = len(remaining)
            break
    return GroupPlan(stops, tuple(rides.values()), route, rejected)
