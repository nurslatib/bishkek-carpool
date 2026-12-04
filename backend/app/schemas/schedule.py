import uuid
from datetime import date, datetime, time
from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.models.schedule import ScheduleStatus
from app.schemas.trip import Point, _one_end

# ISO weekday: Monday = 1 ... Sunday = 7.
Weekday = Annotated[int, Field(ge=1, le=7)]


class _Recurrence(BaseModel):
    """When a schedule repeats (ADR 0010).

    ``local_time`` is a wall-clock time in Asia/Bishkek: the departure or pickup
    time, or the arrival deadline when the ride ends at a hub (ADR 0008).
    """

    weekdays: list[Weekday] = Field(min_length=1, max_length=7)
    local_time: time
    valid_until: date | None = None

    @field_validator("weekdays")
    @classmethod
    def distinct_days(cls, value: list[int]) -> list[int]:
        return sorted(set(value))

    @field_validator("local_time")
    @classmethod
    def whole_minutes(cls, value: time) -> time:
        if value.tzinfo is not None:
            raise ValueError("Schedule time is local to Asia/Bishkek and has no offset")
        return value.replace(second=0, microsecond=0)


class TripScheduleCreate(_Recurrence):
    vehicle_id: uuid.UUID
    origin: Point | None = None
    origin_hub_id: uuid.UUID | None = None
    destination: Point | None = None
    destination_hub_id: uuid.UUID | None = None
    origin_name: str | None = Field(default=None, max_length=120)
    destination_name: str | None = Field(default=None, max_length=120)
    offered_seats: int = Field(ge=1, le=8)
    max_detour_minutes: int = Field(default=15, ge=0, le=120)
    auto_invite: bool = True

    @field_validator("origin_name", "destination_name")
    @classmethod
    def clean_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Point name must contain at least two characters")
        return cleaned

    @model_validator(mode="after")
    def validate_route(self) -> "TripScheduleCreate":
        _one_end(self.origin, self.origin_hub_id)
        _one_end(self.destination, self.destination_hub_id)
        if (self.origin is not None and self.origin_name is None) or (
            self.destination is not None and self.destination_name is None
        ):
            raise ValueError("Point name is required without a hub")
        if (self.origin is not None and self.origin == self.destination) or (
            self.origin_hub_id is not None and self.origin_hub_id == self.destination_hub_id
        ):
            raise ValueError("Origin and destination must differ")
        return self


class RideScheduleCreate(_Recurrence):
    pickup: Point | None = None
    pickup_hub_id: uuid.UUID | None = None
    dropoff: Point | None = None
    dropoff_hub_id: uuid.UUID | None = None
    requested_seats: int = Field(default=1, ge=1, le=8)
    max_walk_minutes: Literal[0, 3, 5] = 5

    @model_validator(mode="after")
    def validate_route(self) -> "RideScheduleCreate":
        _one_end(self.pickup, self.pickup_hub_id)
        _one_end(self.dropoff, self.dropoff_hub_id)
        if (self.pickup is not None and self.pickup == self.dropoff) or (
            self.pickup_hub_id is not None and self.pickup_hub_id == self.dropoff_hub_id
        ):
            raise ValueError("Pickup and dropoff must differ")
        return self


class _ScheduleResponse(BaseModel):
    id: uuid.UUID
    weekdays: list[int]
    local_time: time
    valid_until: date | None
    status: ScheduleStatus
    created_at: datetime
    # The next moment a ride of this schedule is due, if any (an active schedule only).
    next_at: datetime | None = None


class TripScheduleResponse(_ScheduleResponse):
    driver_id: uuid.UUID
    vehicle_id: uuid.UUID
    origin: Point
    destination: Point
    origin_name: str
    destination_name: str
    origin_hub_id: uuid.UUID | None
    destination_hub_id: uuid.UUID | None
    offered_seats: int
    max_detour_minutes: int
    auto_invite: bool


class RideScheduleResponse(_ScheduleResponse):
    passenger_id: uuid.UUID
    pickup: Point
    dropoff: Point
    pickup_hub_id: uuid.UUID | None
    dropoff_hub_id: uuid.UUID | None
    requested_seats: int
    max_walk_minutes: int
