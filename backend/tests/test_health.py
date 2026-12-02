import os

import pytest
from sqlalchemy.exc import OperationalError
from starlette.testclient import TestClient

from app.db.session import get_db
from app.main import app
from app.schemas.trip import RouteGeometry
from app.services.routing import RouteLeg, RouteMetrics, get_routing_provider, get_walking_provider


def test_liveness(client: TestClient) -> None:
    response = client.get("/api/v1/health/live")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


class FakeResult:
    def scalar_one(self) -> str:
        return "3.5.test"


class FakeSession:
    def execute(self, _statement: object) -> FakeResult:
        return FakeResult()


def override_db() -> FakeSession:
    return FakeSession()


def test_readiness_contract(client: TestClient) -> None:
    app.dependency_overrides[get_db] = override_db
    try:
        response = client.get("/api/v1/health/ready")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "database": "ok",
        "postgis_version": "3.5.test",
    }


class BrokenSession:
    def execute(self, _statement: object) -> None:
        raise OperationalError("SELECT 1", {}, RuntimeError("database unavailable"))


def override_broken_db() -> BrokenSession:
    return BrokenSession()


def test_readiness_reports_unavailable_dependency(client: TestClient) -> None:
    app.dependency_overrides[get_db] = override_broken_db
    try:
        response = client.get("/api/v1/health/ready")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 503
    assert response.json() == {"detail": "Database or PostGIS is unavailable"}


def test_routing_readiness_requires_a_usable_geojson_route(client: TestClient) -> None:
    app.dependency_overrides[get_routing_provider] = lambda: None
    try:
        assert client.get("/api/v1/health/routing").status_code == 503
    finally:
        app.dependency_overrides.clear()

    class HealthyProvider:
        def route(self, points: tuple) -> RouteMetrics:
            return RouteMetrics(
                1000,
                100,
                (RouteLeg(1000, 100),),
                RouteGeometry(coordinates=[(74.5966, 42.8746), (74.6212, 42.8463)]),
            )

    app.dependency_overrides[get_routing_provider] = HealthyProvider
    try:
        response = client.get("/api/v1/health/routing")
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_walking_readiness_requires_a_usable_route(client: TestClient) -> None:
    app.dependency_overrides[get_walking_provider] = lambda: None
    try:
        assert client.get("/api/v1/health/walking").status_code == 503
    finally:
        app.dependency_overrides.clear()

    class HealthyProvider:
        def route(self, points: tuple) -> RouteMetrics:
            return RouteMetrics(
                100,
                90,
                (RouteLeg(100, 90),),
                RouteGeometry(coordinates=[(74.5966, 42.8746), (74.598, 42.874)]),
            )

    app.dependency_overrides[get_walking_provider] = HealthyProvider
    try:
        assert client.get("/api/v1/health/walking").json() == {"status": "ok"}
    finally:
        app.dependency_overrides.clear()


@pytest.mark.integration
@pytest.mark.skipif(os.getenv("RUN_DB_TESTS") != "1", reason="PostGIS is not requested")
def test_readiness_with_postgis(client: TestClient) -> None:
    response = client.get("/api/v1/health/ready")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["database"] == "ok"
    assert payload["postgis_version"]
