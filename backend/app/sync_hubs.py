"""Synchronise the hubs table with app/data/hubs.json (ADR 0008).

Usage: python -m app.sync_hubs [path-to-hubs.json]
Runs before the API starts in Compose; safe to repeat.
"""

import sys
from pathlib import Path

from app.db.session import SessionLocal
from app.services.hubs import HUB_FILE, load_hub_file, sync_hubs


def main(argv: list[str]) -> None:
    path = Path(argv[0]) if argv else HUB_FILE
    entries = load_hub_file(path)
    with SessionLocal() as db:
        result = sync_hubs(db, entries)
    print(
        f"Hubs synchronised from {path.name}: {len(entries)} in file, "
        f"{result.created} created, {result.updated} updated, {result.deactivated} deactivated"
    )


if __name__ == "__main__":
    main(sys.argv[1:])
