import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.models.passenger_request import PassengerRequestStatus
from app.schemas.booking import BookingRef
from app.schemas.trip import Point, RoadRoute


class PassengerRequestCreate(BaseModel):
    pickup: Point
    dropoff: Point
    desired_departure_at: datetime
    requested_seats: int = Field(default=1, ge=1, le=8)

    @model_validator(mode="after")
    def validate_route_and_time(self) -> "PassengerRequestCreate":
        if self.pickup == self.dropoff:
            raise ValueError("Pickup and dropoff must differ")
        if (
            self.desired_departure_at.tzinfo is None
            or self.desired_departure_at.utcoffset() is None
        ):
            raise ValueError("Desired departure time must include a timezone offset")
        return self


class PassengerRequestResponse(PassengerRequestCreate):
    id: uuid.UUID
    passenger_id: uuid.UUID
    status: PassengerRequestStatus
    created_at: datetime


class PassengerMatch(BaseModel):
    request: PassengerRequestResponse
    pickup_distance_m: float
    dropoff_distance_m: float
    quality: Literal["preliminary", "road_checked"] = "preliminary"
    detour_minutes: float | None = None
    detour_distance_m: float | None = None
    pickup_eta_at: datetime | None = None
    pickup_time_difference_minutes: float | None = None
    driver_route: RoadRoute | None = None
    shared_route: RoadRoute | None = None
    selected_dropoff: Point | None = None
    walking_minutes: float | None = None
    corridor_m: int | None = None
    # The passenger's active booking or invitation on this trip, if any.
    booking: BookingRef | None = None


class PassengerMatchResponse(BaseModel):
    quality: Literal["preliminary", "road_checked", "mixed"]
    items: list[PassengerMatch]
    limit: int
    offset: int
    reason: (
        Literal[
            "router_unavailable",
            "walking_router_unavailable",
            "no_route",
            "confirmed_route_infeasible",
        ]
        | None
    ) = None
    # Passengers already confirmed on the trip; their stops are part of final_route.
    confirmed_count: int = 0
    baseline_route: RoadRoute | None = None
    final_route: RoadRoute | None = None
    corridor_500: dict | None = None
    corridor_1000: dict | None = None
    assigned_count: int = 0
    rejected: dict[str, int] = Field(default_factory=dict)
    max_extra_distance_m: float | None = None
