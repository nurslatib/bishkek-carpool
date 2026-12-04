import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.models.passenger_request import PassengerRequestStatus
from app.schemas.booking import BookingRef
from app.schemas.trip import Point, RideQuery, RoadRoute


class PassengerRequestCreate(RideQuery):
    pass


class PassengerRequestResponse(BaseModel):
    id: uuid.UUID
    passenger_id: uuid.UUID
    # Resolved points; a hub end also carries its id.
    pickup: Point
    dropoff: Point
    pickup_hub_id: uuid.UUID | None = None
    dropoff_hub_id: uuid.UUID | None = None
    # Exactly one is set: a pickup time, or the deadline at the dropoff hub.
    desired_departure_at: datetime | None = None
    arrive_by: datetime | None = None
    requested_seats: int
    max_walk_minutes: int = 5
    status: PassengerRequestStatus
    # Set for a request created from the passenger's regular schedule (ADR 0010).
    schedule_id: uuid.UUID | None = None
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
    # Planned stops: a pickup or dropoff on the driver's route away from the passenger's
    # own point is a virtual stop the passenger walks to or from (ADR 0009).
    selected_pickup: Point | None = None
    pickup_walking_minutes: float | None = None
    selected_dropoff: Point | None = None
    # The walk from the dropoff to the passenger's own dropoff point.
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
