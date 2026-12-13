"""Virtual stops (ADR 0009): a pickup or dropoff on the driver's route instead of the
passenger's own point; the passenger walks to the pickup or from the dropoff.

Which option is used is decided by the planner and the search with ``stop_cost``.
"""

import json
from collections.abc import Mapping, Sequence

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.schemas.trip import Point, RouteGeometry
from app.services.group_planning import StopOption
from app.services.routing import (
    PointKey,
    RoutingProvider,
    leg_durations,
    point_key,
)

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


WalkTimes = Mapping[tuple[PointKey, PointKey], float | None]


def walk_pairs(
    own: Point, stops: Sequence[Point], *, walk_to_own: bool, avoid: Point
) -> list[tuple[Point, Point]]:
    """The walks ``stop_options`` considers: from ``own`` to each stop, or back.

    ``avoid`` is the passenger's other end: stopping there is no ride.
    """
    seen = {point_key(own), point_key(avoid)}
    pairs = []
    for stop in stops:
        if point_key(stop) in seen:
            continue
        seen.add(point_key(stop))
        pairs.append((stop, own) if walk_to_own else (own, stop))
    return pairs


def walk_times(
    walking_provider: RoutingProvider, pairs: Sequence[tuple[Point, Point]]
) -> WalkTimes:
    """Foot times of many walks at once: one table request if the router has it."""
    durations = leg_durations(walking_provider, pairs)
    return {(point_key(a), point_key(b)): d for (a, b), d in zip(pairs, durations, strict=True)}


def stop_options(
    own: Point,
    stops: Sequence[Point],
    walking_provider: RoutingProvider | None,
    max_walking_seconds: float,
    *,
    walk_to_own: bool,
    avoid: Point,
    walks: WalkTimes | None = None,
) -> tuple[StopOption, ...]:
    """The passenger's own point, then every stop within their walking limit.

    ``walk_to_own``: the walk ends at the own point (a dropoff) instead of starting
    there (a pickup). ``avoid`` is the passenger's other end: stopping there is no ride.
    The walk is the foot router's, from ``walks`` if already known; a stop it cannot
    reach is left out, a failure of the router raises ``RoutingUnavailable``.
    """
    options = [StopOption(own, 0.0)]
    if walking_provider is None or max_walking_seconds <= 0:
        return tuple(options)
    pairs = walk_pairs(own, stops, walk_to_own=walk_to_own, avoid=avoid)
    if walks is None:
        walks = walk_times(walking_provider, pairs)
    for start, end in pairs:
        duration = walks[(point_key(start), point_key(end))]
        if duration is not None and duration <= max_walking_seconds:
            options.append(StopOption(start if walk_to_own else end, duration))
    return tuple(options)
