import json
import math
from dataclasses import dataclass
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

from app.core.config import get_settings
from app.schemas.trip import (
    Point,
    RoadRoute,
    RouteGeometry,
    RoutePreviewResponse,
    SimpleRouteResponse,
)


class RoutingUnavailable(Exception):
    """The configured road router did not provide a trustworthy answer."""


@dataclass(frozen=True)
class RouteLeg:
    distance_m: float
    duration_s: float


@dataclass(frozen=True)
class RouteMetrics:
    distance_m: float
    duration_s: float
    legs: tuple[RouteLeg, ...]
    geometry: RouteGeometry | None = None


@dataclass(frozen=True)
class RouteAssessment:
    compatible: bool
    detour_distance_m: float | None = None
    detour_minutes: float | None = None
    baseline: RouteMetrics | None = None
    via: RouteMetrics | None = None


class RoutingProvider(Protocol):
    def route(self, points: tuple[Point, ...]) -> RouteMetrics | None: ...


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


def _open_url(url: str, timeout: float):
    # Route coordinates must not be forwarded via environment proxies or redirects.
    return build_opener(ProxyHandler({}), _NoRedirectHandler()).open(url, timeout=timeout)


def _nonnegative_number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RoutingUnavailable
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise RoutingUnavailable
    return number


def _route_geometry(value: object) -> RouteGeometry:
    if not isinstance(value, dict) or value.get("type") != "LineString":
        raise RoutingUnavailable
    coordinates = value.get("coordinates")
    if not isinstance(coordinates, list) or len(coordinates) < 2:
        raise RoutingUnavailable
    validated = []
    for coordinate in coordinates:
        if not isinstance(coordinate, list) or len(coordinate) != 2:
            raise RoutingUnavailable
        longitude, latitude = coordinate
        if not (-180 <= _nonnegative_or_signed_number(longitude) <= 180):
            raise RoutingUnavailable
        if not (-90 <= _nonnegative_or_signed_number(latitude) <= 90):
            raise RoutingUnavailable
        validated.append((float(longitude), float(latitude)))
    return RouteGeometry(coordinates=validated)


def _nonnegative_or_signed_number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RoutingUnavailable
    number = float(value)
    if not math.isfinite(number):
        raise RoutingUnavailable
    return number


class OsrmRoutingProvider:
    def __init__(
        self,
        base_url: str,
        timeout_seconds: float,
        max_snap_distance_m: float = 100,
        profile: str = "driving",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.max_snap_distance_m = max_snap_distance_m
        self.profile = profile

    def route(self, points: tuple[Point, ...]) -> RouteMetrics | None:
        coordinates = ";".join(f"{point.longitude:.6f},{point.latitude:.6f}" for point in points)
        url = (
            f"{self.base_url}/route/v1/{self.profile}/{coordinates}"
            "?overview=full&geometries=geojson&steps=false&alternatives=false"
        )
        try:
            with _open_url(url, timeout=self.timeout_seconds) as response:
                body = response.read(1_000_001)
        except HTTPError as exc:
            if exc.code != 400:
                raise RoutingUnavailable from exc
            body = exc.read(1_000_001)
        except (URLError, TimeoutError, OSError) as exc:
            raise RoutingUnavailable from exc
        if len(body) > 1_000_000:
            raise RoutingUnavailable
        try:
            payload = json.loads(body)
            if not isinstance(payload, dict):
                raise RoutingUnavailable
            if payload.get("code") in ("NoRoute", "NoSegment"):
                return None
            if payload.get("code") != "Ok":
                raise RoutingUnavailable
            routes = payload["routes"]
            waypoints = payload["waypoints"]
            if (
                not isinstance(routes, list)
                or not routes
                or not isinstance(waypoints, list)
                or len(waypoints) != len(points)
            ):
                raise RoutingUnavailable
            if any(
                _nonnegative_number(waypoint["distance"]) > self.max_snap_distance_m
                for waypoint in waypoints
            ):
                return None
            route = routes[0]
            legs = route["legs"]
            if not isinstance(legs, list) or len(legs) != len(points) - 1:
                raise RoutingUnavailable
            return RouteMetrics(
                distance_m=_nonnegative_number(route["distance"]),
                duration_s=_nonnegative_number(route["duration"]),
                legs=tuple(
                    RouteLeg(
                        distance_m=_nonnegative_number(leg["distance"]),
                        duration_s=_nonnegative_number(leg["duration"]),
                    )
                    for leg in legs
                ),
                geometry=_route_geometry(route["geometry"]),
            )
        except (KeyError, TypeError, ValueError, IndexError) as exc:
            raise RoutingUnavailable from exc


def assess_route(
    provider: RoutingProvider,
    origin: Point,
    destination: Point,
    pickup: Point,
    dropoff: Point,
    max_detour_minutes: int,
    max_extra_distance_m: float | None = None,
    baseline: RouteMetrics | None = None,
) -> RouteAssessment:
    """One passenger's ride against the driver's own route.

    ``baseline`` is the driver's route without passengers, if already known.
    """
    if baseline is None:
        baseline = provider.route((origin, destination))
    via = provider.route((origin, pickup, dropoff, destination))
    if baseline is None or via is None:
        return RouteAssessment(compatible=False)
    if len(baseline.legs) != 1 or len(via.legs) != 3:
        raise RoutingUnavailable
    # Snapping pickup and dropoff to the same road point is not a ride.
    if via.legs[1].distance_m <= 0:
        return RouteAssessment(compatible=False)
    detour_minutes = max(0.0, (via.duration_s - baseline.duration_s) / 60)
    detour_distance_m = max(0.0, via.distance_m - baseline.distance_m)
    distance_limit = (
        get_settings().matching_max_extra_distance_m
        if max_extra_distance_m is None
        else max_extra_distance_m
    )
    return RouteAssessment(
        compatible=detour_minutes <= max_detour_minutes and detour_distance_m <= distance_limit,
        detour_distance_m=detour_distance_m,
        detour_minutes=detour_minutes,
        baseline=baseline,
        via=via,
    )


def road_route(metrics: RouteMetrics) -> RoadRoute:
    if metrics.geometry is None:
        raise RoutingUnavailable
    return RoadRoute(
        distance_m=metrics.distance_m,
        duration_seconds=metrics.duration_s,
        geometry=metrics.geometry,
    )


def preview_route(
    provider: RoutingProvider | None,
    origin: Point,
    destination: Point,
    pickup: Point,
    dropoff: Point,
    max_detour_minutes: int,
) -> RoutePreviewResponse:
    if provider is None:
        return RoutePreviewResponse(quality="preliminary", reason="router_unavailable")
    try:
        assessment = assess_route(
            provider, origin, destination, pickup, dropoff, max_detour_minutes
        )
        if assessment.baseline is None or assessment.via is None:
            return RoutePreviewResponse(quality="preliminary", reason="no_route")
        return RoutePreviewResponse(
            quality="road_checked",
            compatible=assessment.compatible,
            detour_minutes=assessment.detour_minutes,
            detour_distance_m=assessment.detour_distance_m,
            pickup_duration_seconds=assessment.via.legs[0].duration_s,
            driver_route=road_route(assessment.baseline),
            shared_route=road_route(assessment.via),
        )
    except RoutingUnavailable:
        return RoutePreviewResponse(quality="preliminary", reason="router_unavailable")


def simple_route(
    provider: RoutingProvider | None, origin: Point, destination: Point
) -> SimpleRouteResponse:
    if provider is None:
        return SimpleRouteResponse(quality="preliminary", reason="router_unavailable")
    try:
        metrics = provider.route((origin, destination))
        if metrics is None:
            return SimpleRouteResponse(quality="preliminary", reason="no_route")
        return SimpleRouteResponse(quality="road_checked", route=road_route(metrics))
    except RoutingUnavailable:
        return SimpleRouteResponse(quality="preliminary", reason="router_unavailable")


def get_routing_provider() -> RoutingProvider | None:
    settings = get_settings()
    if not settings.routing_base_url:
        return None
    return OsrmRoutingProvider(
        settings.routing_base_url,
        settings.routing_timeout_seconds,
        settings.routing_max_snap_distance_m,
    )


def get_walking_provider() -> RoutingProvider | None:
    settings = get_settings()
    if not settings.walking_routing_base_url:
        return None
    return OsrmRoutingProvider(
        settings.walking_routing_base_url,
        settings.routing_timeout_seconds,
        settings.routing_max_snap_distance_m,
        profile="foot",
    )
