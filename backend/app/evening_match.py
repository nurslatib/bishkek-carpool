"""Run the evening batch matching by hand (ADR 0010).

Usage: python -m app.evening_match [--date YYYY-MM-DD] [--force]

Without ``--date`` it matches tomorrow (Asia/Bishkek). The scheduler thread of the
API does the same at EVENING_MATCH_TIME; a finished run is not repeated unless
``--force`` is given, and even then trips already handled are skipped.
"""

import argparse
from datetime import UTC, date, datetime, timedelta

from app.db.session import SessionLocal
from app.services.evening import expire_invitations, run_evening
from app.services.routing import get_routing_provider, get_walking_provider
from app.services.schedules import local_date


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.evening_match")
    parser.add_argument("--date", type=date.fromisoformat, help="day to match, YYYY-MM-DD")
    parser.add_argument("--force", action="store_true", help="run again after a finished run")
    args = parser.parse_args(argv)
    now = datetime.now(UTC)
    run_date = args.date or local_date(now) + timedelta(days=1)
    with SessionLocal() as db:
        expired = expire_invitations(db, now)
        report = run_evening(
            db,
            run_date,
            get_routing_provider(),
            get_walking_provider(),
            now=now,
            force=args.force,
        )
    if not report.ran:
        print(f"Evening run for {run_date} is finished or in progress; use --force to repeat")
        return
    print(
        f"Evening run for {run_date}: {report.trips} trips, {report.invitations} invitations, "
        f"{report.deferred} deferred; {expired} invitations expired"
    )


if __name__ == "__main__":
    main()
