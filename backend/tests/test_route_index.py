"""The trip's stored road route and the OSRM travel matrix (ADR 0011).

Synthetic roads: ``LinearCarProvider`` drives straight lines, so the sum of matrix legs
equals a route through the same points. ``StopPenaltyGrid`` adds time at every
intermediate stop, as OSRM does by not turning back there: the matrix is then only a
lower bound and the road check must still decide.
"""

import os
import random
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from pytest import MonkeyPatch
from sqlalchemy import func, select
from starlette.testclient import TestClient
from test_group_planning import GridProvider, candidate, trip
from test_routing import FakeHttpResponse
from test_stage5_integration import LinearCarProvider, create_trip, register_and_login
from test_telegram import rolled_back_session
from test_virtual_stops import walking

from app.main import app
from app.models.trip import Trip
from app.schemas.trip import Point
from app.services.group_planning import BOUND_SLACK_SECONDS, plan_group
from app.services.routing import (
    OsrmRoutingProvider,
    RouteLeg,
    RouteMetrics,
    RoutingUnavailable,
    TravelMatrix,
    get_routing_provider,
    get_walking_provider,
    leg_durations,
)
from app.services.trips import fill_routes

START = {"longitude": 74.55, "latitude": 42.85}
END = {"longitude": 74.65, "latitude": 42.85}
DOOR = {"longitude": 74.60, "latitude": 42.853}  # ~330 m north of the road.
DROPOFF = {"longitude": 74.63, "latitude": 42.85}  # On the road.


def matrix_of(provider, sources, destinations) -> TravelMatrix:
    """A matrix from two-point routes of ``provider``, as OSRM computes it."""
    rows = [[provider.route((a, b)) for b in destinations] for a in sources]
    return TravelMatrix(
        tuple(tuple(None if r is None else r.duration_s for r in row) for row in rows),
        tuple(tuple(None if r is None else r.distance_m for r in row) for row in rows),
    )


class CountingGrid(GridProvider):
    def __init__(self) -> None:
        self.routes: list[tuple[Point, ...]] = []

    def route(self, points: tuple[Point, ...]) -> RouteMetrics:
        self.routes.append(points)
        return super().route(points)


class TableGrid(CountingGrid):
    def table(self, sources, destinations) -> TravelMatrix:
        return matrix_of(GridProvider(), sources, destinations)


class StopPenaltyGrid(TableGrid):
    """Every intermediate stop costs 30 s more than the matrix shows."""

    def route(self, points: tuple[Point, ...]) -> RouteMetrics:
        plain = super().route(points)
        legs = tuple(
            RouteLeg(leg.distance_m, leg.duration_s + (30 if index < len(points) - 2 else 0))
            for index, leg in enumerate(plain.legs)
        )
        return RouteMetrics(
            plain.distance_m, sum(leg.duration_s for leg in legs), legs, plain.geometry
        )


class TableCar(LinearCarProvider):
    """The straight test roads with a matrix; counts road route requests."""

    routes = 0

    def route(self, points: tuple[Point, ...]) -> RouteMetrics:
        TableCar.routes += 1
        return super().route(points)

    def table(self, sources, destinations) -> TravelMatrix:
        return matrix_of(LinearCarProvider(), sources, destinations)


def test_osrm_table_reads_legs_and_drops_points_snapped_too_far(monkeypatch: MonkeyPatch) -> None:
    requested = []

    def fake_open(url: str, timeout: float) -> FakeHttpResponse:
        requested.append(url)
        return FakeHttpResponse(
            {
                "code": "Ok",
                "durations": [[0, 60.5], [61, None]],
                "distances": [[0, 500], [510, None]],
                "sources": [{"distance": 3}, {"distance": 4}],
                "destinations": [{"distance": 3}, {"distance": 250}],
            }
        )

    monkeypatch.setattr("app.services.routing._open_url", fake_open)
    a = Point(longitude=74.6, latitude=42.87)
    b = Point(longitude=74.61, latitude=42.87)
    c = Point(longitude=74.62, latitude=42.87)
    matrix = OsrmRoutingProvider("http://routing.local:5000", 1.5).table([a, b], [a, c])
    # The same point is sent once; c is snapped 250 m away, so it has no legs.
    assert matrix.durations == ((0, None), (61, None))
    assert matrix.distances == ((0, None), (510, None))
    url = urlsplit(requested[0])
    assert (
        url.path == "/table/v1/driving/74.600000,42.870000;74.610000,42.870000;74.620000,42.870000"
    )
    query = parse_qs(url.query)
    assert query["sources"] == ["0;1"] and query["destinations"] == ["0;2"]
    assert query["annotations"] == ["duration,distance"]


def test_osrm_table_splits_requests_beyond_the_table_size(monkeypatch: MonkeyPatch) -> None:
    sizes = []

    def fake_open(url: str, timeout: float) -> FakeHttpResponse:
        parsed = urlsplit(url)
        longitudes = [float(pair.split(",")[0]) for pair in parsed.path.split("/")[-1].split(";")]
        query = parse_qs(parsed.query)
        sources = [longitudes[int(i)] for i in query["sources"][0].split(";")]
        destinations = [longitudes[int(i)] for i in query["destinations"][0].split(";")]
        sizes.append(len(longitudes))
        legs = [[abs(b - a) * 1000 for b in destinations] for a in sources]
        return FakeHttpResponse(
            {
                "code": "Ok",
                "durations": legs,
                "distances": legs,
                "sources": [{"distance": 0}] * len(sources),
                "destinations": [{"distance": 0}] * len(destinations),
            }
        )

    monkeypatch.setattr("app.services.routing._open_url", fake_open)
    points = [Point(longitude=74.5 + i / 100, latitude=42.87) for i in range(7)]
    provider = OsrmRoutingProvider("http://routing.local:5000", 1.5, max_table_coordinates=4)
    matrix = provider.table(points, points)
    assert max(sizes) <= 4 and len(sizes) > 1
    assert matrix.durations[1][5] == pytest.approx(40)
    assert matrix.durations[6][0] == pytest.approx(60)


def test_osrm_table_refusal_is_unavailable(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.services.routing._open_url",
        lambda url, timeout: FakeHttpResponse({"code": "TooBig"}),
    )
    point = Point(longitude=74.6, latitude=42.87)
    with pytest.raises(RoutingUnavailable):
        OsrmRoutingProvider("http://routing.local:5000", 1.5).table([point], [point])


def test_single_legs_come_from_one_table_request() -> None:
    a, b, c = (Point(longitude=x, latitude=0) for x in (0, 1, 3))

    class OnlyTable:
        tables = 0

        def route(self, points):
            raise AssertionError("a leg must come from the matrix")

        def table(self, sources, destinations):
            OnlyTable.tables += 1
            return matrix_of(GridProvider(), sources, destinations)

    assert leg_durations(OnlyTable(), [(a, b), (a, c), (c, b)]) == [60, 180, 120]
    assert OnlyTable.tables == 1
    # Without a matrix: a route per leg, as before.
    grid = CountingGrid()
    assert leg_durations(grid, [(a, b), (c, b)]) == [60, 120]
    assert len(grid.routes) == 2


def seeded_plans(provider_class, seed: int):
    """30 drivers, 12 candidates each, some off the driver's line."""
    rng = random.Random(seed)
    drivers = [trip(y=index / 10, seats=3) for index in range(30)]
    ids = [uuid.UUID(int=index + 1) for index in range(100)]
    reserved: set[uuid.UUID] = set()
    plans, requests = [], 0
    for index, driver in enumerate(drivers):
        provider = provider_class()
        baseline = GridProvider().route((driver.origin, driver.destination))
        offered = [
            candidate(
                driver,
                1 + rng.randrange(5),
                7 + rng.randrange(3),
                y=driver.origin.latitude + rng.choice([0, 0.2, -0.3, 0.5]),
                request_id=ids[(index * 6 + number) % 100],
            )
            for number in range(12)
        ]
        plan = plan_group(driver, baseline, offered, provider, 2000, 10, reserved)
        requests += len(provider.routes)
        plans.append(
            (sorted(str(r.candidate.request.id) for r in plan.rides), plan.route.duration_s)
        )
        reserved.update(r.candidate.request.id for r in plan.rides)
        # Whatever the matrix said, the plan is the road's and keeps the limits.
        assert plan.route.duration_s <= baseline.duration_s + 600 + 0.01
        assert plan.route.distance_m <= baseline.distance_m + 2000 + 0.01
    return plans, requests


@pytest.mark.parametrize("seed", [7, 20261205])
def test_matrix_planner_matches_road_checking_everything(seed: int) -> None:
    exhaustive, exhaustive_requests = seeded_plans(CountingGrid, seed)
    with_matrix, matrix_requests = seeded_plans(TableGrid, seed)
    assert with_matrix == exhaustive
    assert matrix_requests * 4 < exhaustive_requests


def test_stop_penalty_keeps_plans_and_limits() -> None:
    class PenaltyWithoutTable(StopPenaltyGrid):
        table = None

    exhaustive, exhaustive_requests = seeded_plans(PenaltyWithoutTable, 7)
    with_matrix, matrix_requests = seeded_plans(StopPenaltyGrid, 7)
    assert with_matrix == exhaustive
    assert matrix_requests * 4 < exhaustive_requests


def test_matrix_rules_out_without_a_route_and_the_route_has_the_last_word() -> None:
    driver = trip()  # 15 minutes of detour allowed.
    baseline = GridProvider().route((driver.origin, driver.destination))
    # 14.5 minutes of detour by the matrix; two stops add a minute on the road: 15.5.
    tight = candidate(driver, 3, 7, y=7.25)
    far = candidate(driver, 3, 7, y=9)  # 18 minutes even by the matrix.
    provider = StopPenaltyGrid()
    plan = plan_group(driver, baseline, [tight, far], provider, 20000, 60)
    assert not plan.rides
    assert plan.rejected == {"constraints_or_no_route": 2}
    far_pickup = far.request.pickup
    assert not any(far_pickup in points for points in provider.routes)
    assert any(tight.request.pickup in points for points in provider.routes)


def trip_route(db, trip_id: str):
    return db.execute(
        select(Trip.route_distance_m, Trip.route_duration_s, func.ST_AsText(Trip.route)).where(
            Trip.id == uuid.UUID(trip_id)
        )
    ).one()


@pytest.mark.integration
def test_trip_keeps_its_road_route_and_missing_routes_are_filled(db_client: TestClient) -> None:
    _, driver = register_and_login(db_client, "route-driver@example.com")
    departure = datetime.now(UTC) + timedelta(days=1)
    app.dependency_overrides[get_routing_provider] = LinearCarProvider
    routed = create_trip(
        db_client, driver, seats=2, origin=START, destination=END, departure=departure
    )
    app.dependency_overrides[get_routing_provider] = lambda: None
    unrouted = create_trip(
        db_client, driver, seats=2, origin=START, destination=DROPOFF, departure=departure
    )
    session = rolled_back_session()
    db = next(session)
    distance, duration, line = trip_route(db, routed)
    assert (distance, duration) == pytest.approx((10000, 1200))
    assert line == "LINESTRING(74.55 42.85,74.65 42.85)"
    assert trip_route(db, unrouted) == (None, None, None)

    class Down:
        def route(self, points):
            raise RoutingUnavailable

    # A failing router ends the pass quietly; the next tick tries again.
    assert fill_routes(db, Down()) == 0
    assert fill_routes(db, None) == 0
    assert fill_routes(db, LinearCarProvider()) == 1
    assert trip_route(db, unrouted)[:2] == pytest.approx((8000, 960))
    assert fill_routes(db, LinearCarProvider()) == 0
    # After a road data update every upcoming route is computed again.
    assert fill_routes(db, LinearCarProvider(), checked_before=datetime.now(UTC)) == 2
    session.close()


@pytest.mark.integration
def test_search_spends_road_checks_on_trips_passing_by(db_client: TestClient) -> None:
    _, driver = register_and_login(db_client, "route-search-driver@example.com")
    _, passenger = register_and_login(db_client, "route-search-rider@example.com")
    app.dependency_overrides[get_routing_provider] = TableCar
    desired = datetime.now(UTC) + timedelta(days=1)
    # Closer in time, on the same road, but without any detour for the door: the old
    # search spent all five road checks on these.
    for minutes in range(1, 9):
        create_trip(
            db_client,
            driver,
            seats=2,
            origin=START,
            destination=END,
            departure=desired - timedelta(minutes=minutes),
            max_detour_minutes=0,
        )
    good = create_trip(
        db_client,
        driver,
        seats=2,
        origin=START,
        destination=END,
        departure=desired + timedelta(minutes=40),
    )
    # The wrong way, and a road 1.2 km away: the stored routes rule them out in SQL.
    create_trip(db_client, driver, seats=2, origin=END, destination=START, departure=desired)
    far_road = (
        {"longitude": 74.55, "latitude": 42.8635},
        {"longitude": 74.65, "latitude": 42.8635},
    )
    create_trip(
        db_client,
        driver,
        seats=2,
        origin=far_road[0],
        destination=far_road[1],
        departure=desired,
    )
    query = {
        "pickup": DOOR,
        "dropoff": DROPOFF,
        "desired_departure_at": desired.isoformat(),
        "requested_seats": 1,
        "max_walk_minutes": 0,
    }
    TableCar.routes = 0
    found = db_client.post("/api/v1/trips/search", headers=passenger, json=query)
    assert found.status_code == 200, found.text
    body = found.json()
    assert [item["trip"]["id"] for item in body["items"]] == [good]
    assert body["items"][0]["quality"] == "road_checked"
    assert body["quality"] == "road_checked"
    # One trip road-checked: its baseline and the route through the door.
    assert TableCar.routes == 2

    # Without a matrix the first five trips of the page are road-checked and fail; the
    # one that fits is only listed as preliminary.
    app.dependency_overrides[get_routing_provider] = LinearCarProvider
    plain = db_client.post("/api/v1/trips/search", headers=passenger, json=query).json()
    assert plain["quality"] == "mixed"
    assert {item["trip"]["id"]: item["quality"] for item in plain["items"]}[good] == "preliminary"


@pytest.mark.integration
def test_search_without_the_foot_router_picks_up_at_the_door(db_client: TestClient) -> None:
    _, driver = register_and_login(db_client, "route-nofoot-driver@example.com")
    _, passenger = register_and_login(db_client, "route-nofoot-rider@example.com")
    app.dependency_overrides[get_routing_provider] = TableCar
    desired = datetime.now(UTC) + timedelta(days=1)
    trip_id = create_trip(
        db_client, driver, seats=2, origin=START, destination=END, departure=desired
    )

    class FootDown:
        def route(self, points):
            raise RoutingUnavailable

        def table(self, sources, destinations):
            raise RoutingUnavailable

    app.dependency_overrides[get_walking_provider] = FootDown
    found = db_client.post(
        "/api/v1/trips/search",
        headers=passenger,
        json={
            "pickup": DOOR,
            "dropoff": DROPOFF,
            "desired_departure_at": desired.isoformat(),
            "requested_seats": 1,
            "max_walk_minutes": 5,
        },
    )
    assert found.status_code == 200, found.text
    body = found.json()
    # Only virtual stops are lost: the car road check still runs.
    assert body["quality"] == "road_checked"
    [item] = body["items"]
    assert item["trip"]["id"] == trip_id
    assert item["selected_pickup"] == DOOR
    assert item["pickup_walking_minutes"] == 0


@pytest.mark.integration
def test_search_finds_the_virtual_stop_of_a_trip_without_a_stored_route(
    db_client: TestClient,
) -> None:
    _, driver = register_and_login(db_client, "route-unrouted-driver@example.com")
    _, passenger = register_and_login(db_client, "route-unrouted-rider@example.com")
    desired = datetime.now(UTC) + timedelta(days=1)
    # Created while the router was down. One minute of detour: the door (72 s) is out
    # of reach, the road is not.
    app.dependency_overrides[get_routing_provider] = lambda: None
    trip_id = create_trip(
        db_client,
        driver,
        seats=2,
        origin=START,
        destination=END,
        departure=desired,
        max_detour_minutes=1,
    )
    app.dependency_overrides[get_routing_provider] = TableCar
    app.dependency_overrides[get_walking_provider] = walking(120)
    found = db_client.post(
        "/api/v1/trips/search",
        headers=passenger,
        json={
            "pickup": DOOR,
            "dropoff": DROPOFF,
            "desired_departure_at": desired.isoformat(),
            "requested_seats": 1,
            "max_walk_minutes": 5,
        },
    )
    assert found.status_code == 200, found.text
    [item] = found.json()["items"]
    assert item["trip"]["id"] == trip_id
    assert item["quality"] == "road_checked"
    # The stop on the road is found from the fresh route, as without a matrix.
    assert item["selected_pickup"] == {
        "longitude": pytest.approx(DOOR["longitude"], abs=1e-4),
        "latitude": pytest.approx(42.85, abs=1e-4),
    }
    assert item["pickup_walking_minutes"] == pytest.approx(2)


@pytest.mark.integration
def test_driver_proposal_reads_walks_from_one_foot_matrix(db_client: TestClient) -> None:
    _, driver = register_and_login(db_client, "route-plan-driver@example.com")
    departure = datetime.now(UTC) + timedelta(days=1)
    app.dependency_overrides[get_routing_provider] = TableCar
    trip_id = create_trip(
        db_client, driver, seats=3, origin=START, destination=END, departure=departure
    )
    for number, longitude in enumerate((74.58, 74.60, 74.62)):
        _, rider = register_and_login(db_client, f"route-plan-rider-{number}@example.com")
        response = db_client.post(
            "/api/v1/passenger-requests",
            headers=rider,
            json={
                "pickup": {"longitude": longitude, "latitude": 42.853},
                "dropoff": {"longitude": 74.64, "latitude": 42.85},
                "desired_departure_at": (departure + timedelta(minutes=3)).isoformat(),
            },
        )
        assert response.status_code == 201, response.text

    class FootMatrix:
        tables = 0

        def route(self, points):
            raise AssertionError("walks must come from the foot matrix")

        def table(self, sources, destinations):
            FootMatrix.tables += 1
            legs = tuple(tuple(120.0 for _ in destinations) for _ in sources)
            return TravelMatrix(legs, legs)

    def proposal(provider):
        app.dependency_overrides[get_routing_provider] = provider
        response = db_client.get(f"/api/v1/trips/{trip_id}/passengers", headers=driver)
        assert response.status_code == 200, response.text
        body = response.json()
        return (
            sorted(item["request"]["id"] for item in body["items"]),
            body["final_route"]["duration_seconds"],
            [item["pickup_walking_minutes"] for item in body["items"]],
        )

    app.dependency_overrides[get_walking_provider] = FootMatrix
    with_matrix = proposal(TableCar)
    assert FootMatrix.tables == 1
    assert len(with_matrix[0]) == 3 and set(with_matrix[2]) == {2}

    # The same proposal when every walk and every insertion is a route request.
    app.dependency_overrides[get_walking_provider] = walking(120)
    assert proposal(LinearCarProvider) == with_matrix


@pytest.mark.skipif(os.getenv("RUN_OSRM_TESTS") != "1", reason="Live OSRM is not requested")
def test_live_osrm_table_is_exact_for_legs_and_a_bound_for_routes() -> None:
    provider = OsrmRoutingProvider("http://127.0.0.1:5000", 5)
    rng = random.Random(20261205)
    for _ in range(20):
        points = [
            Point(longitude=74.55 + rng.random() / 10, latitude=42.83 + rng.random() * 0.06)
            for _ in range(4)
        ]
        route = provider.route(tuple(points))
        matrix = provider.table(points, points)
        assert route is not None
        legs = [matrix.durations[i][i + 1] for i in range(3)]
        # Not turning back at a stop can only make the route longer than its legs.
        assert sum(legs) <= route.duration_s + BOUND_SLACK_SECONDS
        single = provider.route((points[0], points[1]))
        assert matrix.durations[0][1] == pytest.approx(single.duration_s, abs=0.1)
        assert matrix.distances[0][1] == pytest.approx(single.distance_m, abs=0.1)
