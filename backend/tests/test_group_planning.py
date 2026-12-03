"""Synthetic planner tests: these are not evidence about Bishkek road data."""

import random
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from app.models.passenger_request import PassengerRequestStatus
from app.models.trip import TripStatus
from app.schemas.passenger_request import PassengerRequestResponse
from app.schemas.trip import Point, RouteGeometry, TripResponse
from app.services.group_planning import (
    BookedRide,
    Candidate,
    DropoffOption,
    fixed_candidate,
    plan_group,
)
from app.services.passenger_requests import _local_side, _walking_options
from app.services.routing import RouteLeg, RouteMetrics, RoutingUnavailable


class GridProvider:
    def route(self, points: tuple[Point, ...]) -> RouteMetrics:
        legs = tuple(
            RouteLeg(
                1000 * (abs(b.longitude - a.longitude) + abs(b.latitude - a.latitude)),
                60 * (abs(b.longitude - a.longitude) + abs(b.latitude - a.latitude)),
            )
            for a, b in zip(points, points[1:], strict=False)
        )
        return RouteMetrics(
            sum(leg.distance_m for leg in legs),
            sum(leg.duration_s for leg in legs),
            legs,
            RouteGeometry(coordinates=[(point.longitude, point.latitude) for point in points]),
        )


def trip(y: float = 0, seats: int = 2) -> TripResponse:
    departure = datetime.now(UTC) + timedelta(days=1)
    return TripResponse(
        id=uuid.uuid4(),
        driver_id=uuid.uuid4(),
        vehicle_id=uuid.uuid4(),
        origin=Point(longitude=0, latitude=y),
        destination=Point(longitude=10, latitude=y),
        origin_name="A",
        destination_name="B",
        departure_at=departure,
        offered_seats=seats,
        max_detour_minutes=15,
        status=TripStatus.ACTIVE,
        created_at=datetime.now(UTC),
    )


def candidate(
    driver: TripResponse,
    x1: float,
    x2: float,
    y: float | None = None,
    request_id: uuid.UUID | None = None,
    seats: int = 1,
) -> Candidate:
    offset = driver.origin.latitude if y is None else y
    request = PassengerRequestResponse(
        id=request_id or uuid.uuid4(),
        passenger_id=uuid.uuid4(),
        pickup=Point(longitude=x1, latitude=offset),
        dropoff=Point(longitude=x2, latitude=offset),
        desired_departure_at=driver.departure_at + timedelta(minutes=x1),
        requested_seats=seats,
        status=PassengerRequestStatus.ACTIVE,
        created_at=datetime.now(UTC),
    )
    return Candidate(request, 0, 0, 500, (DropoffOption(request.dropoff, 0),))


def test_group_insertion_preserves_order_capacity_eta_and_fixed_destination() -> None:
    driver = trip()
    provider = GridProvider()
    baseline = provider.route((driver.origin, driver.destination))
    first = candidate(driver, 2, 8)
    second = candidate(driver, 4, 6)
    plan = plan_group(driver, baseline, [first, second], provider, 2000, 10)
    assert {ride.candidate.request.id for ride in plan.rides} == {
        first.request.id,
        second.request.id,
    }
    assert plan.route.distance_m <= baseline.distance_m + 2000
    assert plan.stops[-1].kind == "dropoff"
    assert plan.route.geometry.coordinates[-1] == (10, 0)
    for item in (first, second):
        pickup = next(
            i
            for i, stop in enumerate(plan.stops)
            if stop.request_id == item.request.id and stop.kind == "pickup"
        )
        dropoff = next(
            i
            for i, stop in enumerate(plan.stops)
            if stop.request_id == item.request.id and stop.kind == "dropoff"
        )
        assert pickup < dropoff


def test_total_extra_distance_not_per_passenger_and_seats_per_segment() -> None:
    driver = trip(seats=2)
    provider = GridProvider()
    baseline = provider.route((driver.origin, driver.destination))
    first = candidate(driver, 2, 8, y=0.5, seats=2)
    second = candidate(driver, 4, 6, y=-0.5, seats=2)
    plan = plan_group(driver, baseline, [first, second], provider, 2000, 10)
    assert len(plan.rides) <= 1
    assert plan.route.distance_m <= 12000
    assert plan.rejected["constraints_or_no_route"] >= 1


def test_pickup_eta_checked_not_driver_departure() -> None:
    driver = trip()
    provider = GridProvider()
    baseline = provider.route((driver.origin, driver.destination))
    passenger = candidate(driver, 8, 9)
    plan = plan_group(driver, baseline, [passenger], provider, 2000, 1)
    assert len(plan.rides) == 1
    passenger = passenger.__class__(
        passenger.request.model_copy(
            update={"desired_departure_at": driver.departure_at + timedelta(minutes=30)}
        ),
        passenger.pickup_distance_m,
        passenger.dropoff_distance_m,
        passenger.corridor_m,
        passenger.dropoffs,
    )
    assert not plan_group(driver, baseline, [passenger], provider, 2000, 1).rides


def test_router_failure_never_certifies_partial_group() -> None:
    driver = trip()
    provider = GridProvider()
    baseline = provider.route((driver.origin, driver.destination))

    class FailingProvider(GridProvider):
        def route(self, points: tuple[Point, ...]) -> RouteMetrics:
            raise RoutingUnavailable

    with pytest.raises(RoutingUnavailable):
        plan_group(driver, baseline, [candidate(driver, 2, 8)], FailingProvider(), 2000, 10)


def booked(
    driver: TripResponse, x1: float, x2: float, y: float | None = None, seats: int = 1
) -> BookedRide:
    offset = driver.origin.latitude if y is None else y
    return BookedRide(
        id=uuid.uuid4(),
        pickup=Point(longitude=x1, latitude=offset),
        dropoff=Point(longitude=x2, latitude=offset),
        requested_seats=seats,
    )


def test_fixed_riders_stay_in_route_and_keep_their_seats() -> None:
    driver = trip(seats=2)
    provider = GridProvider()
    baseline = provider.route((driver.origin, driver.destination))
    accepted = booked(driver, 2, 8)
    too_big = candidate(driver, 3, 7, seats=2)
    fits = candidate(driver, 4, 6)
    plan = plan_group(
        driver,
        baseline,
        [too_big, fits],
        provider,
        2000,
        10,
        fixed=[fixed_candidate(accepted)],
    )
    assert plan.fixed_ok
    assert {ride.candidate.request.id for ride in plan.rides} == {accepted.id, fits.request.id}
    assert plan.rejected == {"constraints_or_no_route": 1}


def test_fixed_rider_that_no_longer_fits_invalidates_plan() -> None:
    driver = trip()
    provider = GridProvider()
    baseline = provider.route((driver.origin, driver.destination))
    off_route = booked(driver, 5, 6, y=3)  # +6 km against the 2 km limit.
    plan = plan_group(
        driver,
        baseline,
        [candidate(driver, 2, 8)],
        provider,
        2000,
        10,
        fixed=[fixed_candidate(off_route)],
    )
    assert not plan.fixed_ok
    assert plan.rejected == {"fixed_infeasible": 1}
    assert not plan.rides


def test_fixed_rider_pickup_window_applies_only_with_known_time() -> None:
    driver = trip()
    provider = GridProvider()
    baseline = provider.route((driver.origin, driver.destination))
    late = booked(driver, 9, 9.5)  # Pickup 9 minutes after departure.
    plan = plan_group(driver, baseline, [], provider, 2000, 1, fixed=[fixed_candidate(late)])
    assert plan.fixed_ok
    assert [ride.candidate.request.id for ride in plan.rides] == [late.id]
    timed = replace(late, desired_departure_at=driver.departure_at)
    assert not plan_group(
        driver, baseline, [], provider, 2000, 1, fixed=[fixed_candidate(timed)]
    ).fixed_ok


def test_walking_options_require_foot_route_within_limit() -> None:
    driver = trip()
    request = candidate(driver, 2, 8).request
    options = _walking_options(
        request,
        Point(longitude=7, latitude=0),
        driver.destination,
        GridProvider(),
        90,
    )
    assert {option.point.longitude for option in options} == {7, 8}
    assert {option.point.longitude: option.walking_seconds for option in options} == {
        7: 60,
        8: 0,
    }


def test_local_side_is_only_defined_away_from_centreline() -> None:
    line = [(74.5, 42.87), (74.6, 42.87)]
    assert _local_side(line, Point(longitude=74.55, latitude=42.871)) == 1
    assert _local_side(line, Point(longitude=74.55, latitude=42.869)) == -1
    assert _local_side(line, Point(longitude=74.55, latitude=42.87)) == 0


def test_seeded_30_drivers_100_passengers_no_duplicate_proposals() -> None:
    rng = random.Random(20261012)
    provider = GridProvider()
    drivers = [trip(y=index / 10, seats=3) for index in range(30)]
    request_ids = [uuid.UUID(int=index + 1) for index in range(100)]
    reserved: set[uuid.UUID] = set()
    for index, driver in enumerate(drivers):
        baseline = provider.route((driver.origin, driver.destination))
        offered = [
            candidate(
                driver,
                1 + rng.randrange(5),
                7 + rng.randrange(3),
                request_id=request_ids[(index * 3 + number) % 100],
            )
            for number in range(4)
        ]
        plan = plan_group(driver, baseline, offered, provider, 2000, 10, reserved)
        ids = {ride.candidate.request.id for ride in plan.rides}
        assert not ids & reserved
        assert len(ids) == len(plan.rides)
        assert plan.route.distance_m <= baseline.distance_m + 2000
        assert plan.route.geometry.coordinates[-1] == (
            driver.destination.longitude,
            driver.destination.latitude,
        )
        reserved.update(ids)
