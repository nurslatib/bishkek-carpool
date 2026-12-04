"""Virtual stops: pickups on the driver's route the passenger walks to (ADR 0009).

The driver's road runs straight east along 42.85°N. The passenger's door is 0.003°
north of it: on ``LinearCarProvider`` the door costs the driver 72 s of detour, i.e.
144 s of walking at the 2:1 weight, so a 120 s walk to the road is cheaper.
"""

from datetime import UTC, datetime, timedelta

import pytest
from starlette.testclient import TestClient
from test_hubs import api_session, entry
from test_stage5_integration import LinearCarProvider, create_trip, register_and_login

from app.main import app
from app.schemas.trip import Point, RouteGeometry
from app.services.hubs import sync_hubs
from app.services.routing import (
    RouteLeg,
    RouteMetrics,
    get_routing_provider,
    get_walking_provider,
)

START = {"longitude": 74.55, "latitude": 42.85}
END = {"longitude": 74.65, "latitude": 42.85}
DOOR = {"longitude": 74.58, "latitude": 42.853}
DROPOFF = {"longitude": 74.62, "latitude": 42.85}  # On the road: no detour, no walk.


def walking(seconds: float):
    """A foot router whose every walk takes ``seconds``."""

    class Walk:
        def route(self, points: tuple[Point, ...]) -> RouteMetrics:
            return RouteMetrics(
                seconds,
                seconds,
                (RouteLeg(seconds, seconds),),
                RouteGeometry(coordinates=[(p.longitude, p.latitude) for p in points]),
            )

    return Walk


def use_walking(provider) -> None:
    app.dependency_overrides[get_walking_provider] = provider


def on_road(point: dict) -> bool:
    """The route point nearest to the door, not the door itself."""
    return (
        abs(point["longitude"] - DOOR["longitude"]) < 1e-4 and abs(point["latitude"] - 42.85) < 1e-4
    )


@pytest.fixture
def setup(db_client: TestClient):
    app.dependency_overrides[get_routing_provider] = LinearCarProvider
    use_walking(walking(120))
    _, driver = register_and_login(db_client, "virtual-driver@example.com")
    _, passenger = register_and_login(db_client, "virtual-passenger@example.com")
    departure = datetime.now(UTC) + timedelta(hours=2)
    return db_client, driver, passenger, departure


def publish(client: TestClient, headers, departure: datetime, **ride) -> dict:
    response = client.post(
        "/api/v1/passenger-requests",
        headers=headers,
        json={
            "pickup": DOOR,
            "dropoff": DROPOFF,
            "desired_departure_at": (departure + timedelta(minutes=6)).isoformat(),
            **ride,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def proposal(client: TestClient, headers, trip_id: str) -> dict:
    response = client.get(f"/api/v1/trips/{trip_id}/passengers", headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["quality"] == "road_checked", response.json()
    (match,) = response.json()["items"]
    return match


def invite(client: TestClient, headers, trip_id: str, request_id: str, pickup: dict):
    return client.post(
        f"/api/v1/trips/{trip_id}/invitations",
        headers=headers,
        json={"passenger_request_id": request_id, "pickup": pickup},
    )


def test_driver_picks_up_on_the_route_within_the_passengers_walk(setup) -> None:
    client, driver, passenger, departure = setup
    trip_id = create_trip(
        client, driver, seats=3, origin=START, destination=END, departure=departure
    )
    request = publish(client, passenger, departure)
    assert request["max_walk_minutes"] == 5

    match = proposal(client, driver, trip_id)
    assert on_road(match["selected_pickup"])
    assert match["pickup_walking_minutes"] == pytest.approx(2)
    assert match["detour_minutes"] < 0.1
    assert match["selected_dropoff"] == DROPOFF
    assert match["walking_minutes"] == 0
    pickup = match["selected_pickup"]

    # The server checks the walk itself: too long for 5 minutes, or no foot router.
    use_walking(walking(301))
    too_far = invite(client, driver, trip_id, request["id"], pickup)
    assert too_far.status_code == 422
    assert too_far.json()["detail"] == "Pickup is too far to walk from the passenger's start"
    use_walking(lambda: None)
    no_router = invite(client, driver, trip_id, request["id"], pickup)
    assert no_router.status_code == 503
    assert no_router.json()["detail"] == (
        "Walking router is required for a pickup away from the passenger's start"
    )

    use_walking(walking(120))
    invited = invite(client, driver, trip_id, request["id"], pickup)
    assert invited.status_code == 201, invited.text
    assert invited.json()["pickup"] == pickup
    assert invited.json()["detour_minutes"] < 0.1


def test_passenger_who_does_not_walk_is_picked_up_at_the_door(setup) -> None:
    client, driver, passenger, departure = setup
    trip_id = create_trip(
        client, driver, seats=3, origin=START, destination=END, departure=departure
    )
    request = publish(client, passenger, departure, max_walk_minutes=0)

    match = proposal(client, driver, trip_id)
    assert match["selected_pickup"] == DOOR
    assert match["pickup_walking_minutes"] == 0
    assert match["detour_minutes"] == pytest.approx(1.2)

    moved = invite(client, driver, trip_id, request["id"], {"longitude": 74.58, "latitude": 42.85})
    assert moved.status_code == 422
    assert moved.json()["detail"] == "Pickup is too far to walk from the passenger's start"


def search(client: TestClient, headers, departure: datetime, **ride) -> list[dict]:
    response = client.post(
        "/api/v1/trips/search",
        headers=headers,
        json={
            "pickup": DOOR,
            "dropoff": DROPOFF,
            "desired_departure_at": (departure + timedelta(minutes=6)).isoformat(),
            **ride,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["items"]


def test_search_finds_a_trip_only_a_walk_makes_possible_and_books_it(setup) -> None:
    client, driver, passenger, departure = setup
    # One minute of detour: the door (72 s) is out of reach, the road is not.
    trip_id = create_trip(
        client,
        driver,
        seats=3,
        origin=START,
        destination=END,
        departure=departure,
        max_detour_minutes=1,
    )
    assert search(client, passenger, departure, max_walk_minutes=0) == []
    use_walking(walking(200))
    assert search(client, passenger, departure, max_walk_minutes=3) == []

    use_walking(walking(120))
    (match,) = search(client, passenger, departure)
    assert match["trip"]["id"] == trip_id
    assert match["quality"] == "road_checked"
    assert on_road(match["selected_pickup"])
    assert match["pickup_walking_minutes"] == pytest.approx(2)
    assert match["detour_minutes"] < 0.1
    # The car reaches the road point 0.03° from its start: 360 s on LinearCarProvider.
    eta = datetime.fromisoformat(match["pickup_eta_at"])
    assert abs((eta - departure).total_seconds() - 360) < 1

    booked = client.post(
        "/api/v1/bookings",
        headers=passenger,
        json={"trip_id": trip_id, "pickup": match["selected_pickup"], "dropoff": DROPOFF},
    )
    assert booked.status_code == 201, booked.text
    assert booked.json()["pickup"] == match["selected_pickup"]
    assert booked.json()["route_quality"] == "road_checked"


def test_search_prefers_the_door_when_the_walk_costs_more(setup) -> None:
    client, driver, passenger, departure = setup
    create_trip(client, driver, seats=3, origin=START, destination=END, departure=departure)
    # 150 s of walking against 2 x 72 s of detour: the driver comes to the door.
    use_walking(walking(150))
    (match,) = search(client, passenger, departure)
    assert match["selected_pickup"] == DOOR
    assert match["pickup_walking_minutes"] == 0
    assert match["detour_minutes"] == pytest.approx(1.2)


def test_a_hub_pickup_is_never_moved(setup) -> None:
    client, driver, passenger, departure = setup
    with api_session() as db:
        sync_hubs(db, [entry("test-door", Point(**DOOR))])
    hub_id = next(
        hub["id"]
        for hub in client.get("/api/v1/hubs", headers=passenger).json()
        if hub["code"] == "test-door"
    )
    trip_id = create_trip(
        client, driver, seats=3, origin=START, destination=END, departure=departure
    )
    hub_ride = {"pickup": None, "pickup_hub_id": hub_id}

    (found,) = search(client, passenger, departure, **hub_ride)
    assert found["selected_pickup"] == DOOR
    assert found["pickup_walking_minutes"] == 0

    request = publish(client, passenger, departure, **hub_ride)
    match = proposal(client, driver, trip_id)
    assert match["selected_pickup"] == DOOR
    assert match["pickup_walking_minutes"] == 0
    moved = invite(client, driver, trip_id, request["id"], {"longitude": 74.58, "latitude": 42.85})
    assert moved.status_code == 422
    assert moved.json()["detail"] == "A stop at a hub cannot be moved"


@pytest.mark.parametrize("path", ["/api/v1/trips/search", "/api/v1/passenger-requests"])
def test_walking_limit_is_one_of_the_offered_choices(setup, path: str) -> None:
    client, _, passenger, departure = setup
    response = client.post(
        path,
        headers=passenger,
        json={
            "pickup": DOOR,
            "dropoff": DROPOFF,
            "desired_departure_at": departure.isoformat(),
            "max_walk_minutes": 4,
        },
    )
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"][-1] == "max_walk_minutes"
