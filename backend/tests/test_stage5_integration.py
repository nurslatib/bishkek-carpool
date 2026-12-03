import os
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from pytest import MonkeyPatch
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.testclient import TestClient

from app.core.config import Settings
from app.db.session import engine, get_db
from app.main import app
from app.models.booking import Booking, BookingStatus
from app.models.trip import Trip, TripStatus
from app.models.user import User
from app.models.vehicle import Vehicle
from app.schemas.trip import Point, RouteGeometry
from app.services.bookings import confirm_booking
from app.services.routing import (
    OsrmRoutingProvider,
    RouteLeg,
    RouteMetrics,
    RoutingUnavailable,
    get_routing_provider,
    get_walking_provider,
)
from app.services.trips import point_wkt

pytestmark = pytest.mark.integration


@pytest.fixture
def db_client() -> Iterator[TestClient]:
    if os.getenv("RUN_DB_TESTS") != "1":
        pytest.skip("PostgreSQL/PostGIS integration tests are disabled")
    if not engine.url.database.endswith("_test"):
        pytest.fail("Integration tests require a *_test database")
    with engine.connect() as connection:
        transaction = connection.begin()

        def override_db() -> Iterator[Session]:
            with Session(bind=connection, join_transaction_mode="create_savepoint") as session:
                yield session

        app.dependency_overrides[get_db] = override_db
        try:
            with TestClient(app) as client:
                yield client
        finally:
            app.dependency_overrides.clear()
            transaction.rollback()


def register_and_login(client: TestClient, email: str) -> tuple[dict, dict[str, str]]:
    response = client.post(
        "/api/v1/auth/register",
        json={"name": "Тестовый пользователь", "email": email, "password": "test-password-123"},
    )
    assert response.status_code == 201, response.text
    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "test-password-123"},
    )
    assert login.status_code == 200, login.text
    return response.json(), {"Authorization": f"Bearer {login.json()['access_token']}"}


def test_registration_login_and_vehicle_ownership(db_client: TestClient) -> None:
    user, headers = register_and_login(db_client, " Driver@Example.Com ")
    assert user["email"] == "driver@example.com"
    assert "password_hash" not in user
    assert db_client.get("/api/v1/auth/me", headers=headers).json()["id"] == user["id"]
    assert db_client.get("/api/v1/auth/me").status_code == 401
    assert (
        db_client.post(
            "/api/v1/auth/register",
            json={
                "name": "Ещё один",
                "email": "driver@example.com",
                "password": "test-password-123",
            },
        ).status_code
        == 409
    )
    assert (
        db_client.post(
            "/api/v1/auth/login",
            json={"email": "driver@example.com", "password": "wrong-password"},
        ).status_code
        == 401
    )

    vehicle = db_client.post(
        "/api/v1/vehicles",
        headers=headers,
        json={"make_model": "Toyota Prius", "color": "Белый", "passenger_seats": 3},
    )
    assert vehicle.status_code == 201, vehicle.text
    vehicle_id = vehicle.json()["id"]
    assert db_client.get(f"/api/v1/vehicles/{vehicle_id}", headers=headers).status_code == 200

    _, other_headers = register_and_login(db_client, "other@example.com")
    assert db_client.get(f"/api/v1/vehicles/{vehicle_id}", headers=other_headers).status_code == 404
    assert (
        db_client.put(
            f"/api/v1/vehicles/{vehicle_id}",
            headers=other_headers,
            json={"make_model": "Other", "color": "Red", "passenger_seats": 1},
        ).status_code
        == 404
    )


def test_trip_coordinates_timezone_capacity_and_cancel(db_client: TestClient) -> None:
    _, headers = register_and_login(db_client, "trip@example.com")
    vehicle = db_client.post(
        "/api/v1/vehicles",
        headers=headers,
        json={"make_model": "Honda Fit", "color": "Синий", "passenger_seats": 2},
    ).json()
    departure = datetime.now(ZoneInfo("Asia/Bishkek")) + timedelta(days=2)
    trip_data = {
        "vehicle_id": vehicle["id"],
        "origin": {"longitude": 74.5966, "latitude": 42.8746},
        "destination": {"longitude": 74.6212, "latitude": 42.8463},
        "origin_name": "Центр",
        "destination_name": "Университет",
        "departure_at": departure.isoformat(),
        "offered_seats": 2,
        "max_detour_minutes": 15,
    }
    too_many = db_client.post(
        "/api/v1/trips", headers=headers, json={**trip_data, "offered_seats": 3}
    )
    assert too_many.status_code == 422
    naive_time = db_client.post(
        "/api/v1/trips", headers=headers, json={**trip_data, "departure_at": "2026-12-01T08:00:00"}
    )
    assert naive_time.status_code == 422

    created = db_client.post("/api/v1/trips", headers=headers, json=trip_data)
    assert created.status_code == 201, created.text
    trip = created.json()
    assert trip["origin"] == trip_data["origin"]
    assert trip["destination"] == trip_data["destination"]
    assert datetime.fromisoformat(trip["departure_at"]).utcoffset() is not None
    assert len(db_client.get("/api/v1/trips/me", headers=headers).json()) == 1
    assert db_client.get(f"/api/v1/trips/{trip['id']}", headers=headers).status_code == 200

    _, other_headers = register_and_login(db_client, "passenger@example.com")
    assert db_client.get(f"/api/v1/trips/{trip['id']}", headers=other_headers).status_code == 404
    assert (
        db_client.post(f"/api/v1/trips/{trip['id']}/cancel", headers=other_headers).status_code
        == 404
    )
    assert (
        db_client.put(
            f"/api/v1/vehicles/{vehicle['id']}",
            headers=headers,
            json={"make_model": "Honda Fit", "color": "Синий", "passenger_seats": 1},
        ).status_code
        == 409
    )
    cancelled = db_client.post(f"/api/v1/trips/{trip['id']}/cancel", headers=headers)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert db_client.post(f"/api/v1/trips/{trip['id']}/cancel", headers=headers).status_code == 409


def test_preliminary_matching_filters_distances_and_pagination(db_client: TestClient) -> None:
    _, driver_headers = register_and_login(db_client, "matching-driver@example.com")
    _, passenger_headers = register_and_login(db_client, "matching-passenger@example.com")
    driver_vehicle = db_client.post(
        "/api/v1/vehicles",
        headers=driver_headers,
        json={"make_model": "Toyota Prius", "color": "Blue", "passenger_seats": 3},
    ).json()
    passenger_vehicle = db_client.post(
        "/api/v1/vehicles",
        headers=passenger_headers,
        json={"make_model": "Honda Fit", "color": "White", "passenger_seats": 3},
    ).json()
    departure = datetime.now(ZoneInfo("Asia/Bishkek")) + timedelta(days=2)
    pickup = {"longitude": 74.6, "latitude": 42.87}
    dropoff = {"longitude": 74.61, "latitude": 42.87}

    def make_trip(
        headers: dict[str, str],
        vehicle_id: str,
        origin: dict[str, float] = pickup,
        destination: dict[str, float] = dropoff,
        departure_at: datetime = departure,
        offered_seats: int = 2,
    ) -> str:
        response = db_client.post(
            "/api/v1/trips",
            headers=headers,
            json={
                "vehicle_id": vehicle_id,
                "origin": origin,
                "destination": destination,
                "origin_name": "Start",
                "destination_name": "End",
                "departure_at": departure_at.isoformat(),
                "offered_seats": offered_seats,
            },
        )
        assert response.status_code == 201, response.text
        return response.json()["id"]

    exact_id = make_trip(driver_headers, driver_vehicle["id"])
    shifted_id = make_trip(
        driver_headers,
        driver_vehicle["id"],
        origin={"longitude": 74.6, "latitude": 42.871},
        destination={"longitude": 74.61, "latitude": 42.871},
    )
    make_trip(driver_headers, driver_vehicle["id"], dropoff, pickup)  # Wrong direction.
    make_trip(
        driver_headers,
        driver_vehicle["id"],
        origin={"longitude": 74.7, "latitude": 42.87},
        destination={"longitude": 74.71, "latitude": 42.87},
    )
    make_trip(
        driver_headers,
        driver_vehicle["id"],
        departure_at=departure + timedelta(minutes=61),
    )
    make_trip(driver_headers, driver_vehicle["id"], offered_seats=1)
    cancelled_id = make_trip(driver_headers, driver_vehicle["id"])
    assert (
        db_client.post(f"/api/v1/trips/{cancelled_id}/cancel", headers=driver_headers).status_code
        == 200
    )
    make_trip(passenger_headers, passenger_vehicle["id"])  # Own trip.

    query = {
        "pickup": pickup,
        "dropoff": dropoff,
        "desired_departure_at": departure.isoformat(),
        "requested_seats": 2,
    }
    assert db_client.post("/api/v1/trips/search", json=query).status_code == 401
    response = db_client.post("/api/v1/trips/search", headers=passenger_headers, json=query)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["quality"] == "preliminary"
    assert result["routing_checked"] is False
    assert [item["trip"]["id"] for item in result["items"]] == [exact_id, shifted_id]
    assert result["items"][0]["pickup_distance_m"] < 0.01
    assert 100 < result["items"][1]["pickup_distance_m"] < 120
    assert 100 < result["items"][1]["dropoff_distance_m"] < 120
    assert result["items"][0]["departure_difference_minutes"] < 0.01
    assert "email" not in result["items"][0]["trip"]

    page = db_client.post(
        "/api/v1/trips/search?limit=1&offset=1", headers=passenger_headers, json=query
    )
    assert page.status_code == 200
    assert [item["trip"]["id"] for item in page.json()["items"]] == [shifted_id]


def test_matching_rejects_invalid_request(db_client: TestClient) -> None:
    _, headers = register_and_login(db_client, "matching-validation@example.com")
    departure = datetime.now(ZoneInfo("Asia/Bishkek")) + timedelta(days=1)
    query = {
        "pickup": {"longitude": 74.6, "latitude": 42.87},
        "dropoff": {"longitude": 74.61, "latitude": 42.87},
        "desired_departure_at": departure.isoformat(),
        "requested_seats": 1,
    }
    invalid = [
        {**query, "dropoff": query["pickup"]},
        {**query, "desired_departure_at": "2026-12-01T08:00:00"},
        {**query, "desired_departure_at": "2020-01-01T08:00:00+06:00"},
        {**query, "requested_seats": 0},
        {**query, "pickup": {"longitude": 200, "latitude": 42.87}},
    ]
    for data in invalid:
        response = db_client.post("/api/v1/trips/search", headers=headers, json=data)
        assert response.status_code == 422, response.text


def test_booking_lifecycle_access_and_search_availability(db_client: TestClient) -> None:
    _, driver_headers = register_and_login(db_client, "booking-driver@example.com")
    _, first_headers = register_and_login(db_client, "booking-first@example.com")
    _, second_headers = register_and_login(db_client, "booking-second@example.com")
    _, outsider_headers = register_and_login(db_client, "booking-outsider@example.com")
    vehicle = db_client.post(
        "/api/v1/vehicles",
        headers=driver_headers,
        json={"make_model": "Toyota Prius", "color": "White", "passenger_seats": 3},
    ).json()
    departure = datetime.now(ZoneInfo("Asia/Bishkek")) + timedelta(days=2)
    pickup = {"longitude": 74.6, "latitude": 42.87}
    dropoff = {"longitude": 74.61, "latitude": 42.87}
    trip_response = db_client.post(
        "/api/v1/trips",
        headers=driver_headers,
        json={
            "vehicle_id": vehicle["id"],
            "origin": pickup,
            "destination": dropoff,
            "origin_name": "Start",
            "destination_name": "End",
            "departure_at": departure.isoformat(),
            "offered_seats": 2,
        },
    )
    assert trip_response.status_code == 201, trip_response.text
    trip_id = trip_response.json()["id"]
    request = {
        "trip_id": trip_id,
        "pickup": pickup,
        "dropoff": dropoff,
        "requested_seats": 2,
    }
    assert db_client.post("/api/v1/bookings", json=request).status_code == 401
    assert (
        db_client.post("/api/v1/bookings", headers=driver_headers, json=request).status_code == 422
    )
    assert (
        db_client.post(
            "/api/v1/bookings",
            headers=first_headers,
            json={**request, "requested_seats": 3},
        ).status_code
        == 422
    )
    assert (
        db_client.post(
            "/api/v1/bookings",
            headers=first_headers,
            json={**request, "pickup": {"longitude": 75, "latitude": 42.87}},
        ).status_code
        == 422
    )

    first = db_client.post("/api/v1/bookings", headers=first_headers, json=request)
    assert first.status_code == 201, first.text
    first_id = first.json()["id"]
    assert first.json()["status"] == "pending"
    assert first.json()["pickup"] == pickup
    assert datetime.fromisoformat(first.json()["created_at"]).utcoffset() is not None
    summary = first.json()["trip"]
    assert summary["origin_name"] == "Start" and summary["destination_name"] == "End"
    assert summary["status"] == "active"
    assert datetime.fromisoformat(summary["departure_at"]) == departure
    assert summary["driver_name"] == "Тестовый пользователь"
    assert (summary["vehicle_make_model"], summary["vehicle_color"]) == ("Toyota Prius", "White")
    assert first.json()["passenger_name"] == "Тестовый пользователь"
    assert "email" not in summary and "email" not in first.json()
    assert (
        db_client.post("/api/v1/bookings", headers=first_headers, json=request).status_code == 409
    )
    assert (
        db_client.get(f"/api/v1/bookings/{first_id}", headers=outsider_headers).status_code == 404
    )
    assert (
        db_client.post(f"/api/v1/bookings/{first_id}/confirm", headers=first_headers).status_code
        == 404
    )
    assert len(db_client.get("/api/v1/bookings/me", headers=first_headers).json()) == 1
    assert (
        db_client.get(
            f"/api/v1/bookings/incoming?trip_id={trip_id}", headers=driver_headers
        ).json()[0]["id"]
        == first_id
    )

    second = db_client.post("/api/v1/bookings", headers=second_headers, json=request)
    assert second.status_code == 201, second.text
    second_id = second.json()["id"]
    confirmed = db_client.post(f"/api/v1/bookings/{first_id}/confirm", headers=driver_headers)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == "confirmed"
    assert (
        db_client.post(f"/api/v1/bookings/{second_id}/confirm", headers=driver_headers).status_code
        == 409
    )
    assert (
        db_client.post("/api/v1/bookings", headers=outsider_headers, json=request).status_code
        == 409
    )
    search = {
        "pickup": pickup,
        "dropoff": dropoff,
        "desired_departure_at": departure.isoformat(),
        "requested_seats": 1,
    }
    assert (
        db_client.post("/api/v1/trips/search", headers=outsider_headers, json=search).json()[
            "items"
        ]
        == []
    )

    cancelled = db_client.post(f"/api/v1/bookings/{first_id}/cancel", headers=first_headers)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert (
        db_client.post(f"/api/v1/bookings/{first_id}/cancel", headers=first_headers).status_code
        == 409
    )
    assert (
        len(
            db_client.post("/api/v1/trips/search", headers=outsider_headers, json=search).json()[
                "items"
            ]
        )
        == 1
    )
    assert (
        db_client.post(f"/api/v1/bookings/{second_id}/confirm", headers=driver_headers).json()[
            "status"
        ]
        == "confirmed"
    )
    assert (
        db_client.post(f"/api/v1/trips/{trip_id}/cancel", headers=driver_headers).status_code == 200
    )
    assert (
        db_client.get(f"/api/v1/bookings/{second_id}", headers=second_headers).json()["status"]
        == "cancelled"
    )
    assert (
        db_client.post("/api/v1/bookings", headers=outsider_headers, json=request).status_code
        == 409
    )


def test_booking_rejection_allows_new_request(db_client: TestClient) -> None:
    _, driver_headers = register_and_login(db_client, "reject-driver@example.com")
    _, passenger_headers = register_and_login(db_client, "reject-passenger@example.com")
    vehicle = db_client.post(
        "/api/v1/vehicles",
        headers=driver_headers,
        json={"make_model": "Honda Fit", "color": "Blue", "passenger_seats": 2},
    ).json()
    pickup = {"longitude": 74.6, "latitude": 42.87}
    dropoff = {"longitude": 74.61, "latitude": 42.87}
    trip = db_client.post(
        "/api/v1/trips",
        headers=driver_headers,
        json={
            "vehicle_id": vehicle["id"],
            "origin": pickup,
            "destination": dropoff,
            "origin_name": "Start",
            "destination_name": "End",
            "departure_at": (
                datetime.now(ZoneInfo("Asia/Bishkek")) + timedelta(days=1)
            ).isoformat(),
            "offered_seats": 1,
        },
    ).json()
    request = {"trip_id": trip["id"], "pickup": pickup, "dropoff": dropoff}
    first = db_client.post("/api/v1/bookings", headers=passenger_headers, json=request).json()
    rejected = db_client.post(f"/api/v1/bookings/{first['id']}/reject", headers=driver_headers)
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "rejected"
    assert (
        db_client.post(
            f"/api/v1/bookings/{first['id']}/confirm", headers=driver_headers
        ).status_code
        == 409
    )
    second = db_client.post("/api/v1/bookings", headers=passenger_headers, json=request)
    assert second.status_code == 201
    assert second.json()["id"] != first["id"]
    assert (
        db_client.post(
            f"/api/v1/bookings/{second.json()['id']}/cancel", headers=driver_headers
        ).json()["status"]
        == "cancelled"
    )


def test_parallel_confirmations_never_exceed_trip_seats() -> None:
    if os.getenv("RUN_DB_TESTS") != "1":
        pytest.skip("PostgreSQL/PostGIS integration tests are disabled")
    if not engine.url.database.endswith("_test"):
        pytest.fail("Integration tests require a *_test database")

    driver_id, first_id, second_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    vehicle_id, trip_id = uuid.uuid4(), uuid.uuid4()
    booking_ids = (uuid.uuid4(), uuid.uuid4())
    pickup = Point(longitude=74.6, latitude=42.87)
    dropoff = Point(longitude=74.61, latitude=42.87)
    with Session(engine) as db:
        db.add_all(
            [
                User(id=user_id, name="Test", email=f"{user_id}@example.com", password_hash="test")
                for user_id in (driver_id, first_id, second_id)
            ]
        )
        db.flush()
        db.add(
            Vehicle(
                id=vehicle_id,
                owner_id=driver_id,
                make_model="Test",
                color="Blue",
                passenger_seats=2,
            )
        )
        db.flush()
        db.add(
            Trip(
                id=trip_id,
                driver_id=driver_id,
                vehicle_id=vehicle_id,
                origin=point_wkt(pickup),
                destination=point_wkt(dropoff),
                origin_name="Start",
                destination_name="End",
                departure_at=datetime.now(ZoneInfo("Asia/Bishkek")) + timedelta(days=1),
                offered_seats=2,
                max_detour_minutes=15,
                status=TripStatus.ACTIVE,
            )
        )
        db.flush()
        db.add_all(
            [
                Booking(
                    id=booking_id,
                    trip_id=trip_id,
                    passenger_id=passenger_id,
                    pickup=point_wkt(pickup),
                    dropoff=point_wkt(dropoff),
                    requested_seats=2,
                    status=BookingStatus.PENDING,
                )
                for booking_id, passenger_id in zip(booking_ids, (first_id, second_id), strict=True)
            ]
        )
        db.commit()

    barrier = Barrier(2)

    def attempt(booking_id: uuid.UUID) -> int:
        with Session(engine) as db:
            barrier.wait(timeout=10)
            try:
                confirm_booking(db, booking_id, driver_id, None)
            except HTTPException as exc:
                return exc.status_code
            return 200

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(attempt, booking_ids))
        assert sorted(outcomes) == [200, 409]
        with Session(engine) as db:
            confirmed = db.scalar(
                select(func.count())
                .select_from(Booking)
                .where(Booking.trip_id == trip_id, Booking.status == BookingStatus.CONFIRMED)
            )
            assert confirmed == 1
            pending = db.scalar(
                select(Booking).where(
                    Booking.trip_id == trip_id, Booking.status == BookingStatus.PENDING
                )
            )
            # Bypassing the service: the bookings_trip_capacity trigger still refuses
            # 2 + 2 confirmed seats on a 2-seat trip.
            pending.status = BookingStatus.CONFIRMED
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()
    finally:
        with Session(engine) as db:
            db.execute(delete(Booking).where(Booking.id.in_(booking_ids)))
            db.execute(delete(Trip).where(Trip.id == trip_id))
            db.execute(delete(Vehicle).where(Vehicle.id == vehicle_id))
            db.execute(delete(User).where(User.id.in_((driver_id, first_id, second_id))))
            db.commit()


def test_road_checked_search_booking_and_provider_fallback(
    db_client: TestClient, monkeypatch: MonkeyPatch
) -> None:
    _, driver_headers = register_and_login(db_client, "routing-driver@example.com")
    _, passenger_headers = register_and_login(db_client, "routing-passenger@example.com")
    vehicle = db_client.post(
        "/api/v1/vehicles",
        headers=driver_headers,
        json={"make_model": "Toyota Prius", "color": "Blue", "passenger_seats": 2},
    ).json()
    pickup = {"longitude": 74.6, "latitude": 42.87}
    dropoff = {"longitude": 74.61, "latitude": 42.87}
    departure = datetime.now(ZoneInfo("Asia/Bishkek")) + timedelta(days=2)

    def make_trip(max_detour_minutes: int) -> str:
        response = db_client.post(
            "/api/v1/trips",
            headers=driver_headers,
            json={
                "vehicle_id": vehicle["id"],
                "origin": pickup,
                "destination": dropoff,
                "origin_name": "Start",
                "destination_name": "End",
                "departure_at": departure.isoformat(),
                "offered_seats": 2,
                "max_detour_minutes": max_detour_minutes,
            },
        )
        assert response.status_code == 201, response.text
        return response.json()["id"]

    strict_id = make_trip(5)
    allowed_id = make_trip(10)

    class RoadProvider:
        def route(self, points: tuple[Point, ...]) -> RouteMetrics:
            geometry = RouteGeometry(coordinates=[(74.6, 42.87), (74.61, 42.87)])
            if len(points) == 2:
                return RouteMetrics(1000, 600, (RouteLeg(1000, 600),), geometry)
            return RouteMetrics(
                1500,
                960,
                (RouteLeg(100, 100), RouteLeg(1200, 700), RouteLeg(200, 160)),
                geometry,
            )

    app.dependency_overrides[get_routing_provider] = RoadProvider
    preview_data = {
        "origin": pickup,
        "destination": dropoff,
        "pickup": pickup,
        "dropoff": dropoff,
        "max_detour_minutes": 10,
    }
    assert db_client.post("/api/v1/routing/preview", json=preview_data).status_code == 401
    preview = db_client.post(
        "/api/v1/routing/preview", headers=passenger_headers, json=preview_data
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["quality"] == "road_checked"
    assert preview.json()["shared_route"]["geometry"]["coordinates"][0] == [74.6, 42.87]
    query = {
        "pickup": pickup,
        "dropoff": dropoff,
        "desired_departure_at": departure.isoformat(),
    }
    search = db_client.post("/api/v1/trips/search", headers=passenger_headers, json=query)
    assert search.status_code == 200, search.text
    assert search.json()["quality"] == "road_checked"
    assert search.json()["routing_checked"] is True
    assert [item["trip"]["id"] for item in search.json()["items"]] == [allowed_id]
    assert search.json()["items"][0]["detour_minutes"] == 6
    assert search.json()["items"][0]["detour_distance_m"] == 500
    assert search.json()["items"][0]["quality"] == "road_checked"
    assert search.json()["items"][0]["pickup_eta_at"] is not None
    assert search.json()["items"][0]["pickup_time_difference_minutes"] > 1
    assert search.json()["items"][0]["driver_route"]["geometry"]["type"] == "LineString"
    assert search.json()["items"][0]["shared_route"]["geometry"]["coordinates"]

    # The driver may depart outside the passenger's window but reach pickup inside it.
    late_pickup_query = {
        **query,
        "desired_departure_at": (departure + timedelta(minutes=61)).isoformat(),
    }
    late_pickup = db_client.post(
        "/api/v1/trips/search", headers=passenger_headers, json=late_pickup_query
    )
    assert late_pickup.status_code == 200, late_pickup.text
    assert [item["trip"]["id"] for item in late_pickup.json()["items"]] == [allowed_id]
    assert late_pickup.json()["items"][0]["pickup_time_difference_minutes"] < 60

    too_late_query = {
        **query,
        "desired_departure_at": (departure + timedelta(minutes=63)).isoformat(),
    }
    too_late = db_client.post(
        "/api/v1/trips/search", headers=passenger_headers, json=too_late_query
    )
    assert too_late.status_code == 200
    assert too_late.json()["items"] == []

    with monkeypatch.context() as patcher:
        patcher.setattr(
            "app.services.matching.get_settings",
            lambda: Settings(routing_max_checks_per_search=1),
        )
        mixed = db_client.post("/api/v1/trips/search", headers=passenger_headers, json=query)
        assert mixed.status_code == 200
        assert mixed.json()["quality"] == "mixed"
        assert mixed.json()["routing_checked"] is False

    request = {"pickup": pickup, "dropoff": dropoff}
    assert (
        db_client.post(
            "/api/v1/bookings",
            headers=passenger_headers,
            json={**request, "trip_id": strict_id},
        ).status_code
        == 422
    )
    checked_booking = db_client.post(
        "/api/v1/bookings",
        headers=passenger_headers,
        json={**request, "trip_id": allowed_id},
    )
    assert checked_booking.status_code == 201, checked_booking.text
    assert checked_booking.json()["route_quality"] == "road_checked"
    assert checked_booking.json()["detour_minutes"] == 6
    assert checked_booking.json()["routing_checked_at"] is not None

    class UnavailableProvider:
        def route(self, points: tuple[Point, ...]) -> RouteMetrics:
            raise RoutingUnavailable

    app.dependency_overrides[get_routing_provider] = UnavailableProvider
    unavailable_preview = db_client.post(
        "/api/v1/routing/preview", headers=passenger_headers, json=preview_data
    )
    assert unavailable_preview.status_code == 200
    assert unavailable_preview.json()["quality"] == "preliminary"
    assert unavailable_preview.json()["shared_route"] is None
    fallback_search = db_client.post("/api/v1/trips/search", headers=passenger_headers, json=query)
    assert fallback_search.status_code == 200
    assert fallback_search.json()["quality"] == "preliminary"
    assert all(item["quality"] == "preliminary" for item in fallback_search.json()["items"])
    fallback_late = db_client.post(
        "/api/v1/trips/search", headers=passenger_headers, json=late_pickup_query
    )
    assert fallback_late.status_code == 200
    assert fallback_late.json()["items"] == []
    fallback_booking = db_client.post(
        "/api/v1/bookings",
        headers=passenger_headers,
        json={**request, "trip_id": strict_id},
    )
    assert fallback_booking.status_code == 201, fallback_booking.text
    assert fallback_booking.json()["route_quality"] == "preliminary"
    assert fallback_booking.json()["detour_minutes"] is None


def test_driver_finds_passenger_requests_inside_route_and_roles_share_account(
    db_client: TestClient,
) -> None:
    _, driver_headers = register_and_login(db_client, "role-driver@example.com")
    _, passenger_headers = register_and_login(db_client, "role-passenger@example.com")
    vehicle = db_client.post(
        "/api/v1/vehicles",
        headers=driver_headers,
        json={"make_model": "Toyota Prius", "color": "White", "passenger_seats": 3},
    ).json()
    departure = datetime.now(ZoneInfo("Asia/Bishkek")) + timedelta(days=3)
    origin = {"longitude": 74.57, "latitude": 42.87}
    destination = {"longitude": 74.64, "latitude": 42.87}
    pickup = {"longitude": 74.595, "latitude": 42.87}
    dropoff = {"longitude": 74.61, "latitude": 42.87}
    trip = db_client.post(
        "/api/v1/trips",
        headers=driver_headers,
        json={
            "vehicle_id": vehicle["id"],
            "origin": origin,
            "destination": destination,
            "origin_name": "Start",
            "destination_name": "End",
            "departure_at": departure.isoformat(),
            "offered_seats": 2,
            "max_detour_minutes": 10,
        },
    )
    assert trip.status_code == 201, trip.text
    trip_id = trip.json()["id"]

    def publish(start: dict, end: dict) -> dict:
        response = db_client.post(
            "/api/v1/passenger-requests",
            headers=passenger_headers,
            json={
                "pickup": start,
                "dropoff": end,
                "desired_departure_at": (departure + timedelta(minutes=5)).isoformat(),
            },
        )
        assert response.status_code == 201, response.text
        return response.json()

    along = publish(pickup, dropoff)
    along_second = publish(
        {"longitude": 74.6, "latitude": 42.87},
        {"longitude": 74.62, "latitude": 42.87},
    )
    reverse = publish(dropoff, pickup)
    assert (
        db_client.get("/api/v1/passenger-requests/me", headers=passenger_headers).status_code == 200
    )
    assert db_client.get(f"/api/v1/trips/{trip_id}/passengers").status_code == 401
    assert (
        db_client.get(f"/api/v1/trips/{trip_id}/passengers", headers=passenger_headers).status_code
        == 404
    )

    class AlongRouteProvider:
        def route(self, points: tuple[Point, ...]) -> RouteMetrics:
            legs = tuple(
                RouteLeg(
                    abs(second.longitude - first.longitude) * 100000,
                    abs(second.longitude - first.longitude) * 12000,
                )
                for first, second in zip(points, points[1:], strict=False)
            )
            return RouteMetrics(
                sum(leg.distance_m for leg in legs),
                sum(leg.duration_s for leg in legs),
                legs,
                RouteGeometry(coordinates=[(point.longitude, point.latitude) for point in points]),
            )

    class FootProvider:
        def route(self, points: tuple[Point, ...]) -> None:
            return None

    app.dependency_overrides[get_routing_provider] = AlongRouteProvider
    app.dependency_overrides[get_walking_provider] = FootProvider
    found = db_client.get(f"/api/v1/trips/{trip_id}/passengers", headers=driver_headers)
    assert found.status_code == 200, found.text
    assert found.json()["quality"] == "road_checked"
    assert {item["request"]["id"] for item in found.json()["items"]} == {
        along["id"],
        along_second["id"],
    }
    assert found.json()["items"][0]["detour_distance_m"] <= 2000
    assert found.json()["items"][0]["pickup_eta_at"] is not None
    assert found.json()["items"][0]["driver_route"]["geometry"]["coordinates"]
    assert found.json()["items"][0]["shared_route"]["geometry"]["coordinates"]
    assert found.json()["assigned_count"] == 2
    assert (
        found.json()["final_route"]["distance_m"]
        <= found.json()["baseline_route"]["distance_m"] + 2000
    )

    app.dependency_overrides[get_walking_provider] = lambda: None
    no_foot = db_client.get(f"/api/v1/trips/{trip_id}/passengers", headers=driver_headers)
    assert no_foot.json()["quality"] == "preliminary"
    assert no_foot.json()["reason"] == "walking_router_unavailable"
    assert no_foot.json()["items"] == []
    app.dependency_overrides[get_walking_provider] = FootProvider

    # Passenger-side search must also find a driver whose endpoints are far from pickup.
    search = db_client.post(
        "/api/v1/trips/search",
        headers=passenger_headers,
        json={
            "pickup": pickup,
            "dropoff": dropoff,
            "desired_departure_at": (departure + timedelta(minutes=5)).isoformat(),
        },
    )
    assert search.status_code == 200, search.text
    assert [item["trip"]["id"] for item in search.json()["items"]] == [trip_id]
    assert search.json()["items"][0]["quality"] == "road_checked"

    booking = db_client.post(
        "/api/v1/bookings",
        headers=passenger_headers,
        json={"trip_id": trip_id, "pickup": pickup, "dropoff": dropoff},
    )
    assert booking.status_code == 201, booking.text
    assert booking.json()["route_quality"] == "road_checked"

    app.dependency_overrides[get_routing_provider] = lambda: None
    fallback = db_client.get(f"/api/v1/trips/{trip_id}/passengers", headers=driver_headers)
    assert fallback.status_code == 200, fallback.text
    assert fallback.json()["quality"] == "preliminary"
    assert fallback.json()["items"] == []
    assert fallback.json()["reason"] == "router_unavailable"
    cancelled = db_client.post(
        f"/api/v1/passenger-requests/{along['id']}/cancel", headers=passenger_headers
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert reverse["id"] not in [item["request"]["id"] for item in fallback.json()["items"]]


def test_driver_corridor_expands_to_1000_m_on_full_line(db_client: TestClient) -> None:
    _, driver_headers = register_and_login(db_client, "corridor-driver@example.com")
    _, passenger_headers = register_and_login(db_client, "corridor-passenger@example.com")
    vehicle = db_client.post(
        "/api/v1/vehicles",
        headers=driver_headers,
        json={"make_model": "Test car", "color": "Blue", "passenger_seats": 1},
    ).json()
    departure = datetime.now(ZoneInfo("Asia/Bishkek")) + timedelta(days=2)
    trip = db_client.post(
        "/api/v1/trips",
        headers=driver_headers,
        json={
            "vehicle_id": vehicle["id"],
            "origin": {"longitude": 74.57, "latitude": 42.87},
            "destination": {"longitude": 74.64, "latitude": 42.87},
            "origin_name": "Start",
            "destination_name": "End",
            "departure_at": departure.isoformat(),
            "offered_seats": 1,
            "max_detour_minutes": 15,
        },
    ).json()

    def publish(latitude: float) -> dict:
        response = db_client.post(
            "/api/v1/passenger-requests",
            headers=passenger_headers,
            json={
                "pickup": {"longitude": 74.595, "latitude": latitude},
                "dropoff": {"longitude": 74.61, "latitude": 42.87},
                "desired_departure_at": (departure + timedelta(minutes=5)).isoformat(),
            },
        )
        assert response.status_code == 201, response.text
        return response.json()

    inside = publish(42.876)  # ~667 m from middle of a two-vertex baseline.
    outside = publish(42.882)  # ~1.3 km from the baseline.

    class LinearCarProvider:
        def route(self, points: tuple[Point, ...]) -> RouteMetrics:
            legs = tuple(
                RouteLeg(
                    (abs(b.longitude - a.longitude) + abs(b.latitude - a.latitude)) * 100000,
                    (abs(b.longitude - a.longitude) + abs(b.latitude - a.latitude)) * 12000,
                )
                for a, b in zip(points, points[1:], strict=False)
            )
            return RouteMetrics(
                sum(leg.distance_m for leg in legs),
                sum(leg.duration_s for leg in legs),
                legs,
                RouteGeometry(coordinates=[(p.longitude, p.latitude) for p in points]),
            )

    class FootProvider:
        def route(self, points: tuple[Point, ...]) -> None:
            return None

    app.dependency_overrides[get_routing_provider] = LinearCarProvider
    app.dependency_overrides[get_walking_provider] = FootProvider
    result = db_client.get(f"/api/v1/trips/{trip['id']}/passengers", headers=driver_headers)
    assert result.status_code == 200, result.text
    assert result.json()["quality"] == "road_checked"
    assert [item["request"]["id"] for item in result.json()["items"]] == [inside["id"]]
    assert result.json()["items"][0]["corridor_m"] == 1000
    assert 500 < result.json()["items"][0]["pickup_distance_m"] < 1000
    assert outside["id"] not in [item["request"]["id"] for item in result.json()["items"]]


@pytest.mark.skipif(os.getenv("RUN_OSRM_TESTS") != "1", reason="Live OSRM is not requested")
def test_live_osrm_driver_matches_passenger_request(db_client: TestClient) -> None:
    provider = OsrmRoutingProvider("http://127.0.0.1:5000", 5)
    origin = Point(longitude=74.569, latitude=42.8775)
    destination = Point(longitude=74.625, latitude=42.857)
    pickup = Point(longitude=74.582, latitude=42.872)
    dropoff = Point(longitude=74.61, latitude=42.862)
    via = provider.route((origin, pickup, dropoff, destination))
    assert via is not None and via.geometry is not None
    departure = datetime.now(ZoneInfo("Asia/Bishkek")) + timedelta(days=4)
    desired_pickup = departure + timedelta(seconds=via.legs[0].duration_s)
    _, driver_headers = register_and_login(db_client, "live-driver@example.com")
    _, passenger_headers = register_and_login(db_client, "live-passenger@example.com")
    vehicle = db_client.post(
        "/api/v1/vehicles",
        headers=driver_headers,
        json={"make_model": "Toyota Prius", "color": "White", "passenger_seats": 2},
    ).json()
    trip = db_client.post(
        "/api/v1/trips",
        headers=driver_headers,
        json={
            "vehicle_id": vehicle["id"],
            "origin": origin.model_dump(),
            "destination": destination.model_dump(),
            "origin_name": "Start",
            "destination_name": "End",
            "departure_at": departure.isoformat(),
            "offered_seats": 2,
            "max_detour_minutes": 120,
        },
    )
    assert trip.status_code == 201, trip.text
    request = db_client.post(
        "/api/v1/passenger-requests",
        headers=passenger_headers,
        json={
            "pickup": pickup.model_dump(),
            "dropoff": dropoff.model_dump(),
            "desired_departure_at": desired_pickup.isoformat(),
        },
    )
    assert request.status_code == 201, request.text
    app.dependency_overrides[get_routing_provider] = lambda: provider
    app.dependency_overrides[get_walking_provider] = lambda: OsrmRoutingProvider(
        "http://127.0.0.1:5001", 5, profile="foot"
    )
    found = db_client.get(f"/api/v1/trips/{trip.json()['id']}/passengers", headers=driver_headers)
    assert found.status_code == 200, found.text
    assert [item["request"]["id"] for item in found.json()["items"]] == [request.json()["id"]]
    assert found.json()["items"][0]["quality"] == "road_checked"
    assert found.json()["items"][0]["shared_route"]["geometry"]["coordinates"]


class LinearCarProvider:
    """Straight test roads: metres and seconds grow with coordinate differences."""

    def route(self, points: tuple[Point, ...]) -> RouteMetrics:
        legs = tuple(
            RouteLeg(
                (abs(b.longitude - a.longitude) + abs(b.latitude - a.latitude)) * 100000,
                (abs(b.longitude - a.longitude) + abs(b.latitude - a.latitude)) * 12000,
            )
            for a, b in zip(points, points[1:], strict=False)
        )
        return RouteMetrics(
            sum(leg.distance_m for leg in legs),
            sum(leg.duration_s for leg in legs),
            legs,
            RouteGeometry(coordinates=[(p.longitude, p.latitude) for p in points]),
        )


class NoFootProvider:
    def route(self, points: tuple[Point, ...]) -> None:
        return None


class ShortWalkProvider:
    def route(self, points: tuple[Point, ...]) -> RouteMetrics:
        return RouteMetrics(
            80,
            120,
            (RouteLeg(80, 120),),
            RouteGeometry(coordinates=[(p.longitude, p.latitude) for p in points]),
        )


def create_trip(
    client: TestClient,
    headers: dict[str, str],
    *,
    seats: int,
    origin: dict,
    destination: dict,
    departure: datetime,
    max_detour_minutes: int = 10,
) -> str:
    vehicle = client.post(
        "/api/v1/vehicles",
        headers=headers,
        json={"make_model": "Toyota Prius", "color": "White", "passenger_seats": seats},
    )
    assert vehicle.status_code == 201, vehicle.text
    trip = client.post(
        "/api/v1/trips",
        headers=headers,
        json={
            "vehicle_id": vehicle.json()["id"],
            "origin": origin,
            "destination": destination,
            "origin_name": "Start",
            "destination_name": "End",
            "departure_at": departure.isoformat(),
            "offered_seats": seats,
            "max_detour_minutes": max_detour_minutes,
        },
    )
    assert trip.status_code == 201, trip.text
    return trip.json()["id"]


def test_trip_takes_several_confirmed_passengers_up_to_its_seats(db_client: TestClient) -> None:
    _, driver = register_and_login(db_client, "seats-driver@example.com")
    passengers = [
        register_and_login(db_client, f"seats-passenger-{index}@example.com")[1]
        for index in range(4)
    ]
    departure = datetime.now(ZoneInfo("Asia/Bishkek")) + timedelta(days=1)
    start = {"longitude": 74.6, "latitude": 42.87}
    end = {"longitude": 74.61, "latitude": 42.87}
    trip_id = create_trip(
        db_client, driver, seats=3, origin=start, destination=end, departure=departure
    )

    def book(headers: dict[str, str], seats: int):
        return db_client.post(
            "/api/v1/bookings",
            headers=headers,
            json={"trip_id": trip_id, "pickup": start, "dropoff": end, "requested_seats": seats},
        )

    def confirm(booking_id: str):
        return db_client.post(f"/api/v1/bookings/{booking_id}/confirm", headers=driver)

    def search(seats: int) -> list[dict]:
        return db_client.post(
            "/api/v1/trips/search",
            headers=passengers[3],
            json={
                "pickup": start,
                "dropoff": end,
                "desired_departure_at": departure.isoformat(),
                "requested_seats": seats,
            },
        ).json()["items"]

    first, second, pair = book(passengers[0], 1), book(passengers[1], 1), book(passengers[2], 2)
    for response in (first, second, pair):
        assert response.status_code == 201, response.text
        assert response.json()["initiated_by"] == "passenger"
        assert response.json()["passenger_request_id"] is None
    assert confirm(first.json()["id"]).json()["status"] == "confirmed"
    assert confirm(second.json()["id"]).json()["status"] == "confirmed"
    assert confirm(pair.json()["id"]).status_code == 409  # 2 + 2 seats > 3

    assert [item["trip"]["id"] for item in search(1)] == [trip_id]
    assert search(2) == []
    assert book(passengers[3], 2).status_code == 409

    cancelled = db_client.post(
        f"/api/v1/bookings/{first.json()['id']}/cancel", headers=passengers[0]
    )
    assert cancelled.status_code == 200
    assert confirm(pair.json()["id"]).json()["status"] == "confirmed"
    incoming = db_client.get(f"/api/v1/bookings/incoming?trip_id={trip_id}", headers=driver)
    assert sorted(
        booking["requested_seats"]
        for booking in incoming.json()
        if booking["status"] == "confirmed"
    ) == [1, 2]


def test_driver_invitation_is_decided_by_the_passenger(db_client: TestClient) -> None:
    _, first_driver = register_and_login(db_client, "invite-driver-1@example.com")
    _, second_driver = register_and_login(db_client, "invite-driver-2@example.com")
    passenger_user, passenger = register_and_login(db_client, "invite-passenger@example.com")
    departure = datetime.now(ZoneInfo("Asia/Bishkek")) + timedelta(days=3)
    route = {
        "origin": {"longitude": 74.57, "latitude": 42.87},
        "destination": {"longitude": 74.64, "latitude": 42.87},
        "departure": departure,
    }
    first_trip = create_trip(db_client, first_driver, seats=2, **route)
    second_trip = create_trip(db_client, second_driver, seats=2, **route)
    request = db_client.post(
        "/api/v1/passenger-requests",
        headers=passenger,
        json={
            "pickup": {"longitude": 74.595, "latitude": 42.87},
            "dropoff": {"longitude": 74.61, "latitude": 42.87},
            "desired_departure_at": (departure + timedelta(minutes=5)).isoformat(),
        },
    ).json()

    def invite(trip_id: str, headers: dict[str, str], **extra):
        return db_client.post(
            f"/api/v1/trips/{trip_id}/invitations",
            headers=headers,
            json={"passenger_request_id": request["id"], **extra},
        )

    def proposal(trip_id: str, headers: dict[str, str]) -> dict:
        response = db_client.get(f"/api/v1/trips/{trip_id}/passengers", headers=headers)
        assert response.status_code == 200, response.text
        return response.json()

    def booking_status(booking_id: str) -> str:
        return db_client.get(f"/api/v1/bookings/{booking_id}", headers=passenger).json()["status"]

    # An invitation is a road-checked offer: no router, no invitation.
    app.dependency_overrides[get_routing_provider] = lambda: None
    assert invite(first_trip, first_driver).status_code == 503

    app.dependency_overrides[get_routing_provider] = LinearCarProvider
    app.dependency_overrides[get_walking_provider] = NoFootProvider
    found = proposal(first_trip, first_driver)
    assert [item["request"]["id"] for item in found["items"]] == [request["id"]]
    assert found["items"][0]["booking"] is None
    assert invite(first_trip, passenger).status_code == 404  # Not the passenger's trip.
    far_dropoff = {"longitude": 74.62, "latitude": 42.87}
    assert invite(first_trip, first_driver, dropoff=far_dropoff).status_code == 422

    invitation = invite(first_trip, first_driver)
    assert invitation.status_code == 201, invitation.text
    invited = invitation.json()
    assert invited["initiated_by"] == "driver"
    assert invited["passenger_request_id"] == request["id"]
    assert invited["passenger_id"] == passenger_user["id"]
    assert invited["status"] == "pending"
    assert invited["route_quality"] == "road_checked"
    assert invite(first_trip, first_driver).status_code == 409
    assert proposal(first_trip, first_driver)["items"][0]["booking"] == {
        "id": invited["id"],
        "status": "pending",
        "initiated_by": "driver",
    }
    # Whoever created a booking does not decide on it.
    assert (
        db_client.post(
            f"/api/v1/bookings/{invited['id']}/confirm", headers=first_driver
        ).status_code
        == 404
    )
    mine = db_client.get("/api/v1/bookings/me", headers=passenger).json()
    assert invited["id"] in [booking["id"] for booking in mine]

    app.dependency_overrides[get_walking_provider] = ShortWalkProvider
    competing = invite(second_trip, second_driver, dropoff=far_dropoff)
    assert competing.status_code == 201, competing.text
    assert competing.json()["dropoff"] == far_dropoff

    accepted = db_client.post(f"/api/v1/bookings/{invited['id']}/confirm", headers=passenger)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "confirmed"
    # The request is matched: other invitations are withdrawn and hidden from drivers.
    assert booking_status(competing.json()["id"]) == "cancelled"
    assert invite(second_trip, second_driver).status_code == 409
    assert request["id"] not in [
        item["request"]["id"] for item in proposal(second_trip, second_driver)["items"]
    ]
    planned = proposal(first_trip, first_driver)
    assert planned["confirmed_count"] == 1
    assert planned["items"] == []
    assert [74.595, 42.87] in planned["final_route"]["geometry"]["coordinates"]

    # Cancelling the ride frees the request; cancelling the request withdraws invitations.
    assert (
        db_client.post(f"/api/v1/bookings/{invited['id']}/cancel", headers=passenger).status_code
        == 200
    )
    again = invite(second_trip, second_driver)
    assert again.status_code == 201, again.text
    assert (
        db_client.post(
            f"/api/v1/passenger-requests/{request['id']}/cancel", headers=passenger
        ).status_code
        == 200
    )
    assert booking_status(again.json()["id"]) == "cancelled"


def test_next_confirmation_checks_route_through_all_confirmed_passengers(
    db_client: TestClient,
) -> None:
    _, driver = register_and_login(db_client, "combined-driver@example.com")
    passengers = [
        register_and_login(db_client, f"combined-passenger-{index}@example.com")[1]
        for index in range(2)
    ]
    departure = datetime.now(ZoneInfo("Asia/Bishkek")) + timedelta(days=2)
    trip_id = create_trip(
        db_client,
        driver,
        seats=2,
        origin={"longitude": 74.57, "latitude": 42.87},
        destination={"longitude": 74.64, "latitude": 42.87},
        departure=departure,
        max_detour_minutes=10,
    )

    class StopPenaltyProvider:
        """A 1 km, 10 minute trip; every intermediate stop adds 3 minutes and 50 m."""

        def route(self, points: tuple[Point, ...]) -> RouteMetrics:
            stops = len(points) - 2
            count = len(points) - 1
            distance, duration = 1000 + 50 * stops, 600 + 180 * stops
            return RouteMetrics(
                distance,
                duration,
                tuple(RouteLeg(distance / count, duration / count) for _ in range(count)),
                RouteGeometry(coordinates=[(p.longitude, p.latitude) for p in points]),
            )

    class UnavailableProvider:
        def route(self, points: tuple[Point, ...]) -> RouteMetrics:
            raise RoutingUnavailable

    app.dependency_overrides[get_routing_provider] = StopPenaltyProvider
    bookings = []
    for index, headers in enumerate(passengers):
        response = db_client.post(
            "/api/v1/bookings",
            headers=headers,
            json={
                "trip_id": trip_id,
                "pickup": {"longitude": 74.59 + index / 100, "latitude": 42.87},
                "dropoff": {"longitude": 74.62, "latitude": 42.87},
            },
        )
        # Alone, each passenger costs 6 minutes of the 10 allowed.
        assert response.status_code == 201, response.text
        assert response.json()["detour_minutes"] == 6
        bookings.append(response.json()["id"])

    def confirm(booking_id: str):
        return db_client.post(f"/api/v1/bookings/{booking_id}/confirm", headers=driver)

    assert confirm(bookings[0]).status_code == 200
    # Together they would cost 12 minutes.
    assert confirm(bookings[1]).status_code == 409
    app.dependency_overrides[get_routing_provider] = UnavailableProvider
    assert confirm(bookings[1]).status_code == 503
    # Without a configured router only seats are checked, as for the first booking.
    app.dependency_overrides[get_routing_provider] = lambda: None
    assert confirm(bookings[1]).json()["status"] == "confirmed"
