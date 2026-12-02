import json
from urllib.error import URLError

import pytest
from pytest import MonkeyPatch

from app.schemas.trip import Point, RouteGeometry
from app.services.routing import (
    OsrmRoutingProvider,
    RouteLeg,
    RouteMetrics,
    RoutingUnavailable,
    assess_route,
    preview_route,
    simple_route,
)

ORIGIN = Point(longitude=74.6, latitude=42.87)
PICKUP = Point(longitude=74.601, latitude=42.87)
DROPOFF = Point(longitude=74.609, latitude=42.87)
DESTINATION = Point(longitude=74.61, latitude=42.87)
GEOMETRY = RouteGeometry(coordinates=[(74.6, 42.87), (74.61, 42.87)])


class FakeProvider:
    def __init__(self, via_duration_s: float = 900) -> None:
        self.via_duration_s = via_duration_s
        self.calls: list[tuple[Point, ...]] = []

    def route(self, points: tuple[Point, ...]) -> RouteMetrics:
        self.calls.append(points)
        if len(points) == 2:
            return RouteMetrics(1000, 600, (RouteLeg(1000, 600),), GEOMETRY)
        return RouteMetrics(
            1500,
            self.via_duration_s,
            (RouteLeg(100, 100), RouteLeg(1200, 600), RouteLeg(200, 200)),
            GEOMETRY,
        )


def test_assessment_uses_ordered_waypoints_and_minutes() -> None:
    provider = FakeProvider(via_duration_s=900)
    assessment = assess_route(provider, ORIGIN, DESTINATION, PICKUP, DROPOFF, 5)
    assert provider.calls == [
        (ORIGIN, DESTINATION),
        (ORIGIN, PICKUP, DROPOFF, DESTINATION),
    ]
    assert assessment.compatible is True
    assert assessment.detour_minutes == 5
    assert assessment.detour_distance_m == 500
    assert assessment.baseline is not None
    assert assessment.via is not None

    too_slow = assess_route(
        FakeProvider(via_duration_s=961), ORIGIN, DESTINATION, PICKUP, DROPOFF, 5
    )
    assert too_slow.compatible is False
    too_far = assess_route(provider, ORIGIN, DESTINATION, PICKUP, DROPOFF, 10, 400)
    assert too_far.compatible is False


def test_preview_requires_real_route_geometry() -> None:
    unavailable = preview_route(None, ORIGIN, DESTINATION, PICKUP, DROPOFF, 10)
    assert unavailable.quality == "preliminary"
    assert unavailable.reason == "router_unavailable"
    assert unavailable.driver_route is None

    checked = preview_route(FakeProvider(), ORIGIN, DESTINATION, PICKUP, DROPOFF, 10)
    assert checked.quality == "road_checked"
    assert checked.compatible is True
    assert checked.driver_route is not None
    assert checked.shared_route is not None
    assert checked.shared_route.geometry.coordinates[0] == (74.6, 42.87)
    assert checked.pickup_duration_seconds == 100

    class GeometrylessProvider(FakeProvider):
        def route(self, points: tuple[Point, ...]) -> RouteMetrics:
            metrics = super().route(points)
            return RouteMetrics(metrics.distance_m, metrics.duration_s, metrics.legs)

    malformed = preview_route(GeometrylessProvider(), ORIGIN, DESTINATION, PICKUP, DROPOFF, 10)
    assert malformed.quality == "preliminary"
    assert malformed.driver_route is None


def test_simple_route_requires_provider_and_geometry() -> None:
    assert simple_route(None, ORIGIN, DESTINATION).quality == "preliminary"
    checked = simple_route(FakeProvider(), ORIGIN, DESTINATION)
    assert checked.quality == "road_checked"
    assert checked.route is not None
    assert checked.route.geometry.coordinates[0] == (74.6, 42.87)

    class GeometrylessProvider(FakeProvider):
        def route(self, points: tuple[Point, ...]) -> RouteMetrics:
            metrics = super().route(points)
            return RouteMetrics(metrics.distance_m, metrics.duration_s, metrics.legs)

    invalid = simple_route(GeometrylessProvider(), ORIGIN, DESTINATION)
    assert invalid.quality == "preliminary"
    assert invalid.route is None


class FakeHttpResponse:
    def __init__(self, payload: dict) -> None:
        self.body = json.dumps(payload).encode()

    def __enter__(self) -> "FakeHttpResponse":
        return self

    def __exit__(self, *args: object) -> None:
        pass

    def read(self, size: int) -> bytes:
        return self.body[:size]


def test_osrm_provider_parses_distance_duration_and_coordinate_order(
    monkeypatch: MonkeyPatch,
) -> None:
    requested = []

    def fake_open(url: str, timeout: float) -> FakeHttpResponse:
        requested.append((url, timeout))
        return FakeHttpResponse(
            {
                "code": "Ok",
                "waypoints": [{"distance": 5}, {"distance": 8}],
                "routes": [
                    {
                        "distance": 1200.0,
                        "duration": 180.0,
                        "legs": [{"distance": 1200.0, "duration": 180.0}],
                        "geometry": {
                            "type": "LineString",
                            "coordinates": [[74.6, 42.87], [74.61, 42.87]],
                        },
                    }
                ],
            }
        )

    monkeypatch.setattr("app.services.routing._open_url", fake_open)
    result = OsrmRoutingProvider("http://routing.local:5000", 1.5).route((ORIGIN, DESTINATION))
    assert result.distance_m == 1200
    assert result.duration_s == 180
    assert result.geometry == GEOMETRY
    assert requested == [
        (
            "http://routing.local:5000/route/v1/driving/74.600000,42.870000;"
            "74.610000,42.870000?overview=full&geometries=geojson"
            "&steps=false&alternatives=false",
            1.5,
        )
    ]


def test_osrm_no_route_and_unavailable_are_distinct(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.services.routing._open_url",
        lambda url, timeout: FakeHttpResponse({"code": "NoRoute"}),
    )
    provider = OsrmRoutingProvider("http://routing.local:5000", 1.5)
    assert provider.route((ORIGIN, DESTINATION)) is None

    def unavailable(url: str, timeout: float) -> FakeHttpResponse:
        raise URLError("not available")

    monkeypatch.setattr("app.services.routing._open_url", unavailable)
    with pytest.raises(RoutingUnavailable):
        provider.route((ORIGIN, DESTINATION))


def test_osrm_rejects_malformed_route(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.services.routing._open_url",
        lambda url, timeout: FakeHttpResponse(
            {
                "code": "Ok",
                "waypoints": [{"distance": 0}, {"distance": 0}],
                "routes": [{"distance": 1, "duration": 1, "legs": []}],
            }
        ),
    )
    with pytest.raises(RoutingUnavailable):
        OsrmRoutingProvider("http://routing.local:5000", 1.5).route((ORIGIN, DESTINATION))


def test_osrm_rejects_waypoint_snapped_too_far(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.services.routing._open_url",
        lambda url, timeout: FakeHttpResponse(
            {
                "code": "Ok",
                "waypoints": [{"distance": 101}, {"distance": 0}],
                "routes": [
                    {
                        "distance": 1000,
                        "duration": 100,
                        "legs": [{"distance": 1000, "duration": 100}],
                        "geometry": {
                            "type": "LineString",
                            "coordinates": [[74.6, 42.87], [74.61, 42.87]],
                        },
                    }
                ],
            }
        ),
    )
    assert (
        OsrmRoutingProvider("http://routing.local:5000", 1.5).route((ORIGIN, DESTINATION)) is None
    )


@pytest.mark.parametrize(
    "geometry",
    [
        None,
        {"type": "Point", "coordinates": [74.6, 42.87]},
        {"type": "LineString", "coordinates": [[200, 42.87], [74.61, 42.87]]},
        {"type": "LineString", "coordinates": [[74.6, 42.87]]},
    ],
)
def test_osrm_rejects_invalid_geometry(monkeypatch: MonkeyPatch, geometry: object) -> None:
    monkeypatch.setattr(
        "app.services.routing._open_url",
        lambda url, timeout: FakeHttpResponse(
            {
                "code": "Ok",
                "waypoints": [{"distance": 0}, {"distance": 0}],
                "routes": [
                    {
                        "distance": 1000,
                        "duration": 100,
                        "legs": [{"distance": 1000, "duration": 100}],
                        "geometry": geometry,
                    }
                ],
            }
        ),
    )
    with pytest.raises(RoutingUnavailable):
        OsrmRoutingProvider("http://routing.local:5000", 1.5).route((ORIGIN, DESTINATION))
