import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.models.booking import BookingInitiator, BookingStatus
from app.models.trip import TripStatus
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


class InvitationCreateRequest(BaseModel):
    passenger_request_id: uuid.UUID
    # Stops on the driver's route from the group proposal (ADR 0009): the passenger
    # walks to the pickup from their own pickup point and from the dropoff to their
    # own dropoff point. Each defaults to the passenger's exact point.
    pickup: Point | None = None
    dropoff: Point | None = None


class BookingTrip(BaseModel):
    """What both participants need to recognise the ride; no exact ends."""

    origin_name: str
    destination_name: str
    departure_at: datetime
    # Trips to a hub: the driver is there by then at the latest.
    arrive_by: datetime | None = None
    status: TripStatus
    driver_name: str
    vehicle_make_model: str
    vehicle_color: str
    # Only for a confirmed booking, and only if the driver has a Telegram username.
    driver_telegram_username: str | None = None


class BookingResponse(BaseModel):
    id: uuid.UUID
    trip_id: uuid.UUID
    passenger_id: uuid.UUID
    passenger_request_id: uuid.UUID | None
    initiated_by: BookingInitiator
    pickup: Point
    dropoff: Point
    requested_seats: int
    status: BookingStatus
    route_quality: Literal["preliminary", "road_checked"]
    detour_minutes: float | None
    detour_distance_m: float | None
    routing_checked_at: datetime | None
    # Evening invitations only: accept by then, or the invitation expires (ADR 0010).
    expires_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    trip: BookingTrip
    passenger_name: str
    passenger_telegram_username: str | None = None


class BookingRef(BaseModel):
    """An active booking of a passenger on the driver's trip."""

    id: uuid.UUID
    status: BookingStatus
    initiated_by: BookingInitiator
