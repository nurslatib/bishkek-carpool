"""Hubs and arrival deadlines (ADR 0008)."""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.testclient import TestClient
from test_stage5_integration import (
    LinearCarProvider,
    ShortWalkProvider,
    register_and_login,
)

from app.db.session import get_db
from app.main import app
from app.models.trip import Trip
from app.schemas.trip import Point, RideQuery, TripCreateRequest
from app.services.hubs import HubEntry, HubFile, load_hub_file, sync_hubs
from app.services.routing import get_routing_provider, get_walking_provider
from app.services.trips import point_wkt

BISHKEK = ZoneInfo("Asia/Bishkek")
START = {"longitude": 74.60, "latitude": 42.87}
X = Point(longitude=74.62, latitude=42.87)  # 0.02° from START: 240 s on LinearCarProvider
Y = Point(longitude=74.62, latitude=42.80)


def entry(code: str, location: Point, name: str | None = None) -> HubEntry:
    return HubEntry(
        code=code,
        name=name or f"Тестовый хаб {code}",
        short_name=f"Хаб {code}",
        kind="university",
        location=location,
        source="тест",
    )


def _slot() -> datetime:
    """A half-hour boundary 3–3.5 hours ahead: every time below is future and within 24 h."""
    soon = datetime.now(BISHKEK) + timedelta(hours=3)
    return soon.replace(minute=0, second=0, microsecond=0) + timedelta(
        minutes=30 if soon.minute < 30 else 60
    )


SLOT = _slot()


def at(minutes: int) -> datetime:
    return SLOT + timedelta(minutes=minutes)


@contextmanager
def api_session() -> Iterator[Session]:
    """A session on the test's rolled-back transaction, as the API itself gets."""
    sessions = app.dependency_overrides[get_db]()
    try:
        yield next(sessions)
    finally:
        sessions.close()


@dataclass
class Api:
    client: TestClient
    reader: dict[str, str]

    def hubs(self) -> list[dict]:
        response = self.client.get("/api/v1/hubs", headers=self.reader)
        assert response.status_code == 200, response.text
        return response.json()

    def make_hubs(self, *entries: HubEntry) -> dict[str, str]:
        with api_session() as db:
            sync_hubs(db, list(entries))
        return {hub["code"]: hub["id"] for hub in self.hubs()}


@pytest.fixture
def api(db_client: TestClient) -> Api:
    _, reader = register_and_login(db_client, "hub-reader@example.com")
    app.dependency_overrides[get_routing_provider] = LinearCarProvider
    app.dependency_overrides[get_walking_provider] = ShortWalkProvider
    return Api(db_client, reader)


def vehicle(client: TestClient, headers: dict[str, str], seats: int = 3) -> str:
    response = client.post(
        "/api/v1/vehicles",
        headers=headers,
        json={"make_model": "Honda Fit", "color": "Silver", "passenger_seats": seats},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def trip_to_hub(client, headers, hub_id: str, arrive_by: datetime, **extra) -> dict:
    response = client.post(
        "/api/v1/trips",
        headers=headers,
        json={
            "vehicle_id": vehicle(client, headers),
            "origin": START,
            "origin_name": "Асанбай",
            "destination_hub_id": hub_id,
            "arrive_by": arrive_by.isoformat(),
            "offered_seats": 3,
            "max_detour_minutes": 10,
            **extra,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def ride(pickup: dict, hub_id: str, arrive_by: datetime) -> dict:
    return {"pickup": pickup, "dropoff_hub_id": hub_id, "arrive_by": arrive_by.isoformat()}


# --- the catalogue file and the request rules -------------------------------------------


def test_hub_file_lists_the_pilot_universities_inside_bishkek() -> None:
    hubs = load_hub_file()
    assert {hub.code for hub in hubs} == {"auca", "krsu", "kstu", "knu", "manas"}
    for hub in hubs:
        assert hub.kind == "university"
        assert 74.45 < hub.location.longitude < 74.75
        assert 42.78 < hub.location.latitude < 42.95
        assert "OSM" in hub.source


def test_hub_file_rejects_duplicate_codes_and_unknown_fields() -> None:
    one = entry("same", X).model_dump()
    with pytest.raises(ValidationError, match="unique"):
        HubFile.model_validate({"hubs": [one, one]})
    with pytest.raises(ValidationError):
        HubFile.model_validate({"hubs": [{**one, "radius": 100}]})
    with pytest.raises(ValidationError):
        HubFile.model_validate({"hubs": [{**one, "code": "Not A Code"}]})


def test_trip_and_ride_rules_tie_arrival_deadlines_to_hubs() -> None:
    hub = "6f1b6c1e-6a52-4f6f-9b6e-0d7a0b4f3a11"
    base = {"vehicle_id": hub, "origin": START, "origin_name": "Асанбай", "offered_seats": 1}
    arrive = at(30).isoformat()
    TripCreateRequest(**base, destination_hub_id=hub, arrive_by=arrive)
    for wrong in (
        {"destination_hub_id": hub, "departure_at": arrive},  # to a hub: a deadline
        {"destination": X.model_dump(), "destination_name": "Б", "arrive_by": arrive},
        {"destination": X.model_dump(), "destination_hub_id": hub, "arrive_by": arrive},
        {"destination": X.model_dump(), "departure_at": arrive},  # a point needs a name
    ):
        with pytest.raises(ValidationError):
            TripCreateRequest(**base, **wrong)
    with pytest.raises(ValidationError, match="Origin and destination must differ"):
        TripCreateRequest(
            **{**base, "origin": None, "origin_name": None},
            origin_hub_id=hub,
            destination_hub_id=hub,
            arrive_by=arrive,
        )

    RideQuery(pickup=START, dropoff_hub_id=hub, arrive_by=arrive)
    RideQuery(pickup_hub_id=hub, dropoff=X, desired_departure_at=arrive)
    with pytest.raises(ValidationError, match="Rides to a hub need arrive_by"):
        RideQuery(pickup=START, dropoff_hub_id=hub, desired_departure_at=arrive)
    with pytest.raises(ValidationError, match="Rides to a hub need arrive_by"):
        RideQuery(pickup=START, dropoff=X, arrive_by=arrive)
    with pytest.raises(ValidationError, match="Each end needs either a point or a hub"):
        RideQuery(dropoff=X, desired_departure_at=arrive)


# --- PostGIS ---------------------------------------------------------------------------


@pytest.mark.integration
def test_sync_makes_the_active_hubs_exactly_the_file(api: Api) -> None:
    with api_session() as db:
        first = sync_hubs(db, [entry("test-x", X), entry("test-y", Y)])
        assert (first.created, first.updated) == (2, 0)
        again = sync_hubs(db, [entry("test-x", X), entry("test-y", Y)])
        assert (again.created, again.updated, again.deactivated) == (0, 0, 0)
        moved = sync_hubs(db, [entry("test-x", Y, name="Переехал"), entry("test-y", Y)])
        assert (moved.created, moved.updated, moved.deactivated) == (0, 1, 0)
        dropped = sync_hubs(db, [entry("test-x", Y, name="Переехал")])
        assert (dropped.created, dropped.updated, dropped.deactivated) == (0, 0, 1)
    listed = api.hubs()
    assert [(hub["code"], hub["name"]) for hub in listed] == [("test-x", "Переехал")]
    assert listed[0]["location"] == Y.model_dump()
    with api_session() as db:
        back = sync_hubs(db, [entry("test-x", Y, name="Переехал"), entry("test-y", Y)])
    assert (back.created, back.updated, back.deactivated) == (0, 1, 0)
    assert api.client.get("/api/v1/hubs").status_code == 401


@pytest.mark.integration
def test_trip_to_hub_leaves_in_time_for_its_full_detour(api: Api) -> None:
    hubs = api.make_hubs(entry("test-x", X))
    _, driver = register_and_login(api.client, "hub-driver@example.com")
    arrive_by = at(20)
    trip = trip_to_hub(api.client, driver, hubs["test-x"], arrive_by)
    assert trip["destination"] == X.model_dump()
    assert trip["destination_name"] == "Хаб test-x"
    assert trip["destination_hub_id"] == hubs["test-x"]
    assert datetime.fromisoformat(trip["arrive_by"]) == arrive_by
    # 4 min of road plus the 10 min detour budget, rounded down to the minute.
    assert datetime.fromisoformat(trip["departure_at"]) == at(6)

    from_hub = api.client.post(
        "/api/v1/trips",
        headers=driver,
        json={
            "vehicle_id": vehicle(api.client, driver),
            "origin_hub_id": hubs["test-x"],
            "destination": START,
            "destination_name": "Асанбай",
            "departure_at": at(120).isoformat(),
            "offered_seats": 2,
        },
    )
    assert from_hub.status_code == 201, from_hub.text
    assert from_hub.json()["origin"] == X.model_dump()
    assert from_hub.json()["arrive_by"] is None

    def create(**changes):
        body = {
            "vehicle_id": vehicle(api.client, driver),
            "origin": START,
            "origin_name": "Асанбай",
            "destination_hub_id": hubs["test-x"],
            "arrive_by": arrive_by.isoformat(),
            "offered_seats": 1,
            **changes,
        }
        return api.client.post("/api/v1/trips", headers=driver, json=body)

    too_soon = datetime.now(BISHKEK) + timedelta(minutes=5)
    assert create(arrive_by=too_soon.isoformat()).json()["detail"] == (
        "Arrival is too soon for this route"
    )
    unknown = create(destination_hub_id="6f1b6c1e-6a52-4f6f-9b6e-0d7a0b4f3a11")
    assert (unknown.status_code, unknown.json()["detail"]) == (422, "Hub not found")
    app.dependency_overrides[get_routing_provider] = lambda: None
    assert create().status_code == 503
    with api_session() as db:
        sync_hubs(db, [entry("test-y", Y)])
    app.dependency_overrides[get_routing_provider] = LinearCarProvider
    assert create().json()["detail"] == "Hub not found"  # deactivated


@pytest.mark.integration
def test_rider_to_hub_finds_trips_arriving_by_the_deadline(api: Api) -> None:
    hubs = api.make_hubs(entry("test-x", X), entry("test-y", Y))
    _, driver = register_and_login(api.client, "deadline-driver@example.com")
    on_time = trip_to_hub(api.client, driver, hubs["test-x"], at(20))
    trip_to_hub(api.client, driver, hubs["test-x"], at(40))  # late
    trip_to_hub(api.client, driver, hubs["test-x"], at(-30))  # 60 min early
    trip_to_hub(api.client, driver, hubs["test-y"], at(20))  # other hub
    _, rider = register_and_login(api.client, "deadline-rider@example.com")
    query = ride({"longitude": 74.605, "latitude": 42.87}, hubs["test-x"], at(30))

    found = api.client.post("/api/v1/trips/search", headers=rider, json=query)
    assert found.status_code == 200, found.text
    items = found.json()["items"]
    assert [item["trip"]["id"] for item in items] == [on_time["id"]]
    assert items[0]["arrival_difference_minutes"] == 10
    assert items[0]["departure_difference_minutes"] is None
    assert items[0]["quality"] == "road_checked"
    assert items[0]["pickup_time_difference_minutes"] is None
    assert datetime.fromisoformat(items[0]["pickup_eta_at"]) == at(7)

    request = api.client.post("/api/v1/passenger-requests", headers=rider, json=query)
    assert request.status_code == 201, request.text
    body = request.json()
    assert body["dropoff"] == X.model_dump()
    assert (body["dropoff_hub_id"], body["desired_departure_at"]) == (hubs["test-x"], None)

    past = ride(START, hubs["test-x"], datetime.now(BISHKEK) - timedelta(minutes=1))
    late = api.client.post("/api/v1/trips/search", headers=rider, json=past)
    assert late.json()["detail"] == "Arrival time must be in the future"


@pytest.mark.integration
def test_driver_to_hub_gets_its_riders_and_invites_only_in_time(api: Api) -> None:
    hubs = api.make_hubs(entry("test-x", X), entry("test-y", Y))
    _, driver = register_and_login(api.client, "hub-proposal-driver@example.com")
    trip = trip_to_hub(api.client, driver, hubs["test-x"], at(20))

    def publish(email: str, body: dict) -> str:
        _, headers = register_and_login(api.client, email)
        response = api.client.post("/api/v1/passenger-requests", headers=headers, json=body)
        assert response.status_code == 201, response.text
        return response.json()["id"]

    on_the_way = {"longitude": 74.605, "latitude": 42.87}
    fits = publish("fits@example.com", ride(on_the_way, hubs["test-x"], at(30)))
    earlier = publish("earlier@example.com", ride(on_the_way, hubs["test-x"], at(10)))
    publish("other-hub@example.com", ride(on_the_way, hubs["test-y"], at(30)))
    publish("much-later@example.com", ride(on_the_way, hubs["test-x"], at(60)))
    # An ordinary rider along the way still matches a trip to a hub by pickup time.
    plain = publish(
        "plain@example.com",
        {
            "pickup": {"longitude": 74.61, "latitude": 42.87},
            "dropoff": {"longitude": 74.619, "latitude": 42.87},
            "desired_departure_at": at(10).isoformat(),
        },
    )

    found = api.client.get(f"/api/v1/trips/{trip['id']}/passengers", headers=driver)
    assert found.status_code == 200, found.text
    items = {item["request"]["id"]: item for item in found.json()["items"]}
    assert set(items) == {fits, plain}
    assert items[fits]["pickup_time_difference_minutes"] is None
    assert items[plain]["pickup_time_difference_minutes"] is not None

    invite = f"/api/v1/trips/{trip['id']}/invitations"
    refused = api.client.post(invite, headers=driver, json={"passenger_request_id": earlier})
    assert (refused.status_code, refused.json()["detail"]) == (
        422,
        "Trip does not arrive at the passenger's hub in time",
    )
    invited = api.client.post(invite, headers=driver, json={"passenger_request_id": fits})
    assert invited.status_code == 201, invited.text
    assert datetime.fromisoformat(invited.json()["trip"]["arrive_by"]) == at(20)

    demand = next(hub for hub in api.hubs() if hub["code"] == "test-x")
    assert sum(slot["passengers"] for slot in demand["arrivals"]) == 3  # fits, earlier, later
    assert sum(slot["free_seats"] for slot in demand["arrivals"]) == 3
    slot = next(slot for slot in demand["arrivals"] if slot["passengers"] and slot["free_seats"])
    assert datetime.fromisoformat(slot["at"]) == at(0)


@pytest.mark.integration
def test_departures_from_a_hub_count_riders_and_seats(api: Api) -> None:
    hubs = api.make_hubs(entry("test-x", X))
    _, driver = register_and_login(api.client, "evening-driver@example.com")
    trip = api.client.post(
        "/api/v1/trips",
        headers=driver,
        json={
            "vehicle_id": vehicle(api.client, driver),
            "origin_hub_id": hubs["test-x"],
            "destination": START,
            "destination_name": "Асанбай",
            "departure_at": at(10).isoformat(),
            "offered_seats": 2,
        },
    )
    assert trip.status_code == 201, trip.text
    _, rider = register_and_login(api.client, "evening-rider@example.com")
    query = {
        "pickup_hub_id": hubs["test-x"],
        "dropoff": {"longitude": 74.605, "latitude": 42.87},
        "desired_departure_at": at(15).isoformat(),
        "requested_seats": 2,
    }
    assert (
        api.client.post("/api/v1/passenger-requests", headers=rider, json=query).status_code == 201
    )
    found = api.client.post("/api/v1/trips/search", headers=rider, json=query)
    assert [item["trip"]["id"] for item in found.json()["items"]] == [trip.json()["id"]]

    hub = api.hubs()[0]
    assert hub["arrivals"] == []
    assert [
        (datetime.fromisoformat(slot["at"]), slot["passengers"], slot["free_seats"])
        for slot in hub["departures"]
    ] == [(at(0), 2, 2)]


@pytest.mark.integration
def test_database_ties_arrival_deadlines_to_hubs(api: Api) -> None:
    _, driver = register_and_login(api.client, "constraint-driver@example.com")
    vehicle_id = vehicle(api.client, driver)
    me = api.client.get("/api/v1/auth/me", headers=driver).json()
    with api_session() as db, pytest.raises(IntegrityError, match="trip_arrive_by_iff_hub"):
        db.add(
            Trip(
                driver_id=uuid.UUID(me["id"]),
                vehicle_id=uuid.UUID(vehicle_id),
                origin=point_wkt(Point(**START)),
                destination=point_wkt(X),
                origin_name="А",
                destination_name="Б",
                departure_at=at(0),
                arrive_by=at(30),
                offered_seats=1,
                max_detour_minutes=5,
            )
        )
        db.flush()
