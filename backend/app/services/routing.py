import json
import math
from collections.abc import Sequence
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


@dataclass(frozen=True)
class TravelMatrix:
    """Road times and lengths, ``[source][destination]``; ``None`` where there is no road.

    Each entry is a separate shortest path. A route through several points forbids
    turning back at them, so the sum of its legs here never exceeds its duration:
    a lower bound, not a route (ADR 0011). Lengths are not a bound.
    """

    durations: tuple[tuple[float | None, ...], ...]
    distances: tuple[tuple[float | None, ...], ...]


class RoutingProvider(Protocol):
    def route(self, points: tuple[Point, ...]) -> RouteMetrics | None: ...


class TableProvider(Protocol):
    """An optional capability of a provider: many legs in one request."""

    def table(self, sources: Sequence[Point], destinations: Sequence[Point]) -> TravelMatrix: ...


PointKey = tuple[float, float]


def point_key(point: Point) -> PointKey:
    """A point as the router sees it: six decimals, about 0.1 m."""
    return (round(point.longitude, 6), round(point.latitude, 6))


def has_table(provider: object) -> bool:
    return callable(getattr(provider, "table", None))


def leg_durations(
    provider: RoutingProvider, pairs: Sequence[tuple[Point, Point]]
) -> list[float | None]:
    """Durations of single legs, ``None`` where there is no road.

    One table request if the provider has one: for two points a table entry and a
    route are the same road path. Otherwise a route per leg.
    """
    if not pairs:
        return []
    if has_table(provider):
        sources = list({point_key(a): a for a, _ in pairs}.values())
        destinations = list({point_key(b): b for _, b in pairs}.values())
        matrix = provider.table(sources, destinations)
        row = {point_key(point): index for index, point in enumerate(sources)}
        column = {point_key(point): index for index, point in enumerate(destinations)}
        return [matrix.durations[row[point_key(a)]][column[point_key(b)]] for a, b in pairs]
    durations: list[float | None] = []
    for pair in pairs:
        route = provider.route(pair)
        if route is not None:
            road_route(route)
        durations.append(None if route is None else route.duration_s)
    return durations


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
        max_table_coordinates: int = 100,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.max_snap_distance_m = max_snap_distance_m
        self.profile = profile
        self.max_table_coordinates = max_table_coordinates

    def _fetch(self, service: str, points: Sequence[Point], query: str, max_bytes: int) -> dict:
        coordinates = ";".join(f"{point.longitude:.6f},{point.latitude:.6f}" for point in points)
        url = f"{self.base_url}/{service}/v1/{self.profile}/{coordinates}?{query}"
        try:
            with _open_url(url, timeout=self.timeout_seconds) as response:
                body = response.read(max_bytes + 1)
        except HTTPError as exc:
            if exc.code != 400:
                raise RoutingUnavailable from exc
            body = exc.read(max_bytes + 1)
        except (URLError, TimeoutError, OSError) as exc:
            raise RoutingUnavailable from exc
        if len(body) > max_bytes:
            raise RoutingUnavailable
        try:
            payload = json.loads(body)
        except ValueError as exc:
            raise RoutingUnavailable from exc
        if not isinstance(payload, dict):
            raise RoutingUnavailable
        return payload

    def route(self, points: tuple[Point, ...]) -> RouteMetrics | None:
        payload = self._fetch(
            "route",
            points,
            "overview=full&geometries=geojson&steps=false&alternatives=false",
            1_000_000,
        )
        try:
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

    def table(self, sources: Sequence[Point], destinations: Sequence[Point]) -> TravelMatrix:
        """All source-destination legs, in as few requests as the table size allows.

        A point the router cannot snap within ``max_snap_distance_m`` gets ``None``
        legs, as a route through it gets no route.
        """
        durations = [[None] * len(destinations) for _ in sources]
        distances = [[None] * len(destinations) for _ in sources]
        limit = self.max_table_coordinates
        if len({point_key(point) for point in (*sources, *destinations)}) <= limit:
            blocks = [(range(len(sources)), range(len(destinations)))]
        else:
            # Half the table for sources, half for destinations; coordinates may repeat.
            rows, columns = limit // 2, limit - limit // 2
            blocks = [
                (
                    range(r, min(r + rows, len(sources))),
                    range(c, min(c + columns, len(destinations))),
                )
                for r in range(0, len(sources), rows)
                for c in range(0, len(destinations), columns)
            ]
        for row_range, column_range in blocks:
            self._table_block(sources, destinations, row_range, column_range, durations, distances)
        return TravelMatrix(
            durations=tuple(tuple(row) for row in durations),
            distances=tuple(tuple(row) for row in distances),
        )

    def _table_block(
        self,
        sources: Sequence[Point],
        destinations: Sequence[Point],
        row_range: range,
        column_range: range,
        durations: list[list[float | None]],
        distances: list[list[float | None]],
    ) -> None:
        points: list[Point] = []
        index: dict[PointKey, int] = {}

        def locate(point: Point) -> int:
            key = point_key(point)
            if key not in index:
                index[key] = len(points)
                points.append(point)
            return index[key]

        source_ids = [locate(sources[row]) for row in row_range]
        destination_ids = [locate(destinations[column]) for column in column_range]
        payload = self._fetch(
            "table",
            points,
            "annotations=duration,distance"
            f"&sources={';'.join(map(str, source_ids))}"
            f"&destinations={';'.join(map(str, destination_ids))}",
            5_000_000,
        )
        try:
            if payload.get("code") != "Ok":
                raise RoutingUnavailable
            table_durations = payload["durations"]
            table_distances = payload["distances"]
            snapped_sources = [
                _nonnegative_number(waypoint["distance"]) <= self.max_snap_distance_m
                for waypoint in payload["sources"]
            ]
            snapped_destinations = [
                _nonnegative_number(waypoint["distance"]) <= self.max_snap_distance_m
                for waypoint in payload["destinations"]
            ]
            if (
                len(table_durations) != len(source_ids)
                or len(table_distances) != len(source_ids)
                or len(snapped_sources) != len(source_ids)
                or len(snapped_destinations) != len(destination_ids)
            ):
                raise RoutingUnavailable
            for i, row in enumerate(row_range):
                if len(table_durations[i]) != len(destination_ids) or len(
                    table_distances[i]
                ) != len(destination_ids):
                    raise RoutingUnavailable
                for j, column in enumerate(column_range):
                    duration, distance = table_durations[i][j], table_distances[i][j]
                    if duration is None or distance is None:
                        continue
                    if not (snapped_sources[i] and snapped_destinations[j]):
                        continue
                    durations[row][column] = _nonnegative_number(duration)
                    distances[row][column] = _nonnegative_number(distance)
        except (KeyError, TypeError, IndexError) as exc:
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
        max_table_coordinates=settings.routing_table_max_coordinates,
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
        max_table_coordinates=settings.routing_table_max_coordinates,
    )
