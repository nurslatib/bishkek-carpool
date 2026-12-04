"""Hubs: the catalogue file, its synchronisation and open demand per hub (ADR 0008)."""

import json
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import HTTPException, status
from geoalchemy2 import Geometry, WKTElement
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import cast, func, literal_column, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models.booking import Booking, BookingStatus
from app.models.hub import Hub, HubKind
from app.models.passenger_request import PassengerRequest, PassengerRequestStatus
from app.models.trip import Trip, TripStatus
from app.schemas.hub import HubResponse, HubSlot
from app.schemas.trip import Point
from app.services.trip_plan import confirmed_seats

HUB_FILE = Path(__file__).resolve().parents[1] / "data" / "hubs.json"
DEMAND_HOURS = 24
SLOTS_PER_DIRECTION = 6
# Half-hour buckets; literal SQL so that SELECT and GROUP BY render the same expression.
_STRIDE = literal_column("interval '30 minutes'")
_ORIGIN = literal_column("timestamptz '2000-01-01 00:00:00+00'")


class HubEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,31}$")
    name: str = Field(min_length=2, max_length=160)
    short_name: str = Field(min_length=2, max_length=60)
    kind: HubKind
    location: Point
    # Where the point comes from (e.g. OSM object); for people maintaining the file.
    source: str = Field(min_length=2, max_length=300)


class HubFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hubs: list[HubEntry]

    @model_validator(mode="after")
    def unique_codes(self) -> "HubFile":
        codes = [hub.code for hub in self.hubs]
        if len(codes) != len(set(codes)):
            raise ValueError("Hub codes must be unique")
        return self


def load_hub_file(path: Path = HUB_FILE) -> list[HubEntry]:
    return HubFile.model_validate(json.loads(path.read_text(encoding="utf-8"))).hubs


@dataclass(frozen=True)
class SyncResult:
    created: int
    updated: int
    deactivated: int


def sync_hubs(db: Session, entries: list[HubEntry]) -> SyncResult:
    """Make the active hubs exactly the given entries; idempotent and safe to run in parallel."""
    created = updated = 0
    if entries:
        statement = insert(Hub).values(
            [
                {
                    "id": uuid.uuid4(),
                    "code": entry.code,
                    "name": entry.name,
                    "short_name": entry.short_name,
                    "kind": entry.kind,
                    "location": WKTElement(
                        f"POINT({entry.location.longitude} {entry.location.latitude})", srid=4326
                    ),
                    "is_active": True,
                }
                for entry in entries
            ]
        )
        new = statement.excluded
        changed = or_(
            Hub.name != new.name,
            Hub.short_name != new.short_name,
            Hub.kind != new.kind,
            ~Hub.is_active,
            func.ST_AsBinary(Hub.location) != func.ST_AsBinary(new.location),
        )
        statement = statement.on_conflict_do_update(
            index_elements=[Hub.code],
            set_={
                "name": new.name,
                "short_name": new.short_name,
                "kind": new.kind,
                "location": new.location,
                "is_active": True,
            },
            where=changed,
        ).returning(literal_column("xmax = 0"))
        # Only inserted or actually changed rows come back; xmax = 0 marks an insert.
        for (inserted,) in db.execute(statement):
            if inserted:
                created += 1
            else:
                updated += 1
    deactivated = db.execute(
        update(Hub)
        .where(Hub.is_active, Hub.code.not_in([entry.code for entry in entries]))
        .values(is_active=False)
        .returning(Hub.id)
    ).all()
    db.commit()
    return SyncResult(created, updated, len(deactivated))


@dataclass(frozen=True)
class ResolvedHub:
    id: uuid.UUID
    short_name: str
    point: Point


def _hub_projection():
    point_geometry = Geometry(geometry_type="POINT", srid=4326)
    return select(
        Hub,
        func.ST_X(cast(Hub.location, point_geometry)),
        func.ST_Y(cast(Hub.location, point_geometry)),
    )


def resolve_hub(db: Session, hub_id: uuid.UUID) -> ResolvedHub:
    row = db.execute(_hub_projection().where(Hub.id == hub_id, Hub.is_active)).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Hub not found")
    hub, longitude, latitude = row
    return ResolvedHub(hub.id, hub.short_name, Point(longitude=longitude, latitude=latitude))


def resolve_end(db: Session, point: Point | None, hub_id: uuid.UUID | None) -> Point:
    """The point of a ride end given as a point or as a hub (exactly one is set)."""
    if hub_id is not None:
        return resolve_hub(db, hub_id).point
    assert point is not None
    return point


def _bucket(column):
    return func.date_bin(_STRIDE, column, _ORIGIN)


def _unmatched():
    return ~(
        select(Booking.id)
        .where(
            Booking.passenger_request_id == PassengerRequest.id,
            Booking.status == BookingStatus.CONFIRMED,
        )
        .exists()
    )


def _passengers(db: Session, hub_column, time_column, now: datetime, horizon: datetime):
    bucket = _bucket(time_column)
    return db.execute(
        select(hub_column, bucket, func.sum(PassengerRequest.requested_seats))
        .where(
            PassengerRequest.status == PassengerRequestStatus.ACTIVE,
            hub_column.is_not(None),
            time_column > now,
            time_column <= horizon,
            _unmatched(),
        )
        .group_by(hub_column, bucket)
    ).all()


def _free_seats(db: Session, hub_column, time_column, now: datetime, horizon: datetime):
    per_trip = (
        select(
            hub_column.label("hub_id"),
            _bucket(time_column).label("slot"),
            (Trip.offered_seats - confirmed_seats()).label("free"),
        )
        .where(
            Trip.status == TripStatus.ACTIVE,
            hub_column.is_not(None),
            Trip.departure_at > now,
            time_column <= horizon,
        )
        .subquery()
    )
    return db.execute(
        select(per_trip.c.hub_id, per_trip.c.slot, func.sum(per_trip.c.free))
        .where(per_trip.c.free > 0)
        .group_by(per_trip.c.hub_id, per_trip.c.slot)
    ).all()


def _slots(passengers, free_seats) -> dict[uuid.UUID, list[HubSlot]]:
    by_hub: dict[uuid.UUID, dict[datetime, list[int]]] = defaultdict(
        lambda: defaultdict(lambda: [0, 0])
    )
    for hub_id, slot, seats in passengers:
        by_hub[hub_id][slot][0] += int(seats)
    for hub_id, slot, seats in free_seats:
        by_hub[hub_id][slot][1] += int(seats)
    return {
        hub_id: [
            HubSlot(at=slot, passengers=counts[0], free_seats=counts[1])
            for slot, counts in sorted(slots.items())[:SLOTS_PER_DIRECTION]
        ]
        for hub_id, slots in by_hub.items()
    }


def list_hubs(db: Session, now: datetime | None = None) -> list[HubResponse]:
    """Active hubs with the open demand of the next 24 hours in half-hour slots.

    Arrivals count requests and trips to the hub by their deadline, departures
    those leaving it by their pickup or departure time. Only counts are exposed.
    """
    now = now or datetime.now(UTC)
    horizon = now + timedelta(hours=DEMAND_HOURS)
    arrivals = _slots(
        _passengers(db, PassengerRequest.dropoff_hub_id, PassengerRequest.arrive_by, now, horizon),
        _free_seats(db, Trip.destination_hub_id, Trip.arrive_by, now, horizon),
    )
    departures = _slots(
        _passengers(
            db,
            PassengerRequest.pickup_hub_id,
            PassengerRequest.desired_departure_at,
            now,
            horizon,
        ),
        _free_seats(db, Trip.origin_hub_id, Trip.departure_at, now, horizon),
    )
    rows = db.execute(_hub_projection().where(Hub.is_active).order_by(Hub.short_name, Hub.code))
    return [
        HubResponse(
            id=hub.id,
            code=hub.code,
            name=hub.name,
            short_name=hub.short_name,
            kind=hub.kind,
            location=Point(longitude=longitude, latitude=latitude),
            arrivals=arrivals.get(hub.id, []),
            departures=departures.get(hub.id, []),
        )
        for hub, longitude, latitude in rows
    ]
