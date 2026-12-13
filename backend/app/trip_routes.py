"""Store the road routes of upcoming trips (ADR 0011).

Usage: python -m app.trip_routes [--all]

Without ``--all`` only trips without a route are filled in, as the scheduler thread
does every tick. ``--all`` recomputes every upcoming active trip, e.g. after the OSRM
graph was rebuilt from new map data.
"""

import argparse
from datetime import UTC, datetime

from app.db.session import SessionLocal
from app.services.routing import get_routing_provider
from app.services.trips import fill_routes


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.trip_routes")
    parser.add_argument("--all", action="store_true", help="recompute routes already stored")
    args = parser.parse_args(argv)
    provider = get_routing_provider()
    if provider is None:
        print("ROUTING_BASE_URL is not set: no routes to store")
        return
    started = datetime.now(UTC)
    stored = 0
    with SessionLocal() as db:
        while True:
            batch = fill_routes(
                db, provider, checked_before=started if args.all else None, limit=100
            )
            stored += batch
            # A batch short of routes means trips without a road or a failing router.
            if batch < 100:
                break
    print(f"Stored routes of {stored} upcoming trips")


if __name__ == "__main__":
    main()
