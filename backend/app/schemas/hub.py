import uuid
from datetime import datetime

from pydantic import BaseModel

from app.models.hub import HubKind
from app.schemas.trip import Point


class HubSlot(BaseModel):
    """Open demand around one half hour: unmatched passengers and free seats."""

    at: datetime
    passengers: int
    free_seats: int


class HubResponse(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    short_name: str
    kind: HubKind
    location: Point
    # Next 24 hours: rides arriving at the hub (by deadline) and leaving it.
    arrivals: list[HubSlot]
    departures: list[HubSlot]
