import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.models.booking import BookingStatus
from app.schemas.trip import Point


class BookingCreateRequest(BaseModel):
    trip_id: uuid.UUID
    pickup: Point
    dropoff: Point
    requested_seats: int = Field(default=1, ge=1, le=8)

    @model_validator(mode="after")
    def validate_route(self) -> "BookingCreateRequest":
        if self.pickup == self.dropoff:
            raise ValueError("Pickup and dropoff must differ")
        return self


class BookingResponse(BaseModel):
    id: uuid.UUID
    trip_id: uuid.UUID
    passenger_id: uuid.UUID
    pickup: Point
    dropoff: Point
    requested_seats: int
    status: BookingStatus
    route_quality: Literal["preliminary", "road_checked"]
    detour_minutes: float | None
    detour_distance_m: float | None
    routing_checked_at: datetime | None
    created_at: datetime
    updated_at: datetime
