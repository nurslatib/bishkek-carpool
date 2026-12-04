"""Virtual stops (ADR 0009): a pickup or dropoff on the driver's route instead of the
passenger's own point; the passenger walks to the pickup or from the dropoff.

Which option is used is decided by the planner and the search with ``stop_cost``.
"""

import json
from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.schemas.trip import Point, RouteGeometry
from app.services.group_planning import StopOption
from app.services.routing import RoutingProvider, road_route

# Metres for Bishkek: UTM zone 43N.
METRIC_SRID = 32643


def walk_limit_seconds(max_walk_minutes: int) -> float:
    """The passenger's own limit, capped by ``MATCHING_WALKING_LIMIT_SECONDS``."""
    return min(max_walk_minutes * 60, get_settings().matching_walking_limit_seconds)


def closest_on_line(line, point):
    """SQL: the point of ``line`` nearest to ``point``, both SRID 4326 geometries.

    The nearest point is found in metres and returned as WGS84 longitude/latitude.
    """
    return func.ST_Transform(
        func.ST_ClosestPoint(
            func.ST_Transform(line, METRIC_SRID), func.ST_Transform(point, METRIC_SRID)
        ),
        4326,
    )


def nearest_on_route(db: Session, geometry: RouteGeometry, point: Point) -> Point:
    line = func.ST_GeomFromGeoJSON(json.dumps(geometry.model_dump()))
    nearest = closest_on_line(
        line, func.ST_SetSRID(func.ST_MakePoint(point.longitude, point.latitude), 4326)
    )
    longitude, latitude = db.execute(select(func.ST_X(nearest), func.ST_Y(nearest))).one()
    return Point(longitude=longitude, latitude=latitude)


def _key(point: Point) -> tuple[float, float]:
    return (round(point.longitude, 6), round(point.latitude, 6))


def stop_options(
    own: Point,
    stops: Sequence[Point],
    walking_provider: RoutingProvider | None,
    max_walking_seconds: float,
    *,
    walk_to_own: bool,
    avoid: Point,
) -> tuple[StopOption, ...]:
    """The passenger's own point, then every stop within their walking limit.

    ``walk_to_own``: the walk ends at the own point (a dropoff) instead of starting
    there (a pickup). ``avoid`` is the passenger's other end: stopping there is no ride.
    The walk is the foot router's; a stop it cannot reach is left out, a failure of
    the router raises ``RoutingUnavailable``.
    """
    options = [StopOption(own, 0.0)]
    if walking_provider is None or max_walking_seconds <= 0:
        return tuple(options)
    seen = {_key(own), _key(avoid)}
    for stop in stops:
        if _key(stop) in seen:
            continue
        seen.add(_key(stop))
        walk = walking_provider.route((stop, own) if walk_to_own else (own, stop))
        if walk is None:
            continue
        road_route(walk)
        if walk.duration_s <= max_walking_seconds:
            options.append(StopOption(stop, walk.duration_s))
    return tuple(options)
