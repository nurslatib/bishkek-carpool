import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.models.trip import TripStatus


class Point(BaseModel):
    longitude: float = Field(ge=-180, le=180)
    latitude: float = Field(ge=-90, le=90)


def _aware(moment: datetime | None, message: str) -> None:
    if moment is not None and (moment.tzinfo is None or moment.utcoffset() is None):
        raise ValueError(message)


def _one_end(point: Point | None, hub_id: uuid.UUID | None) -> None:
    if (point is None) == (hub_id is None):
        raise ValueError("Each end needs either a point or a hub")


class TripCreateRequest(BaseModel):
    """Each end is a point or a hub (ADR 0008).

    A trip to a hub gives ``arrive_by`` and the departure is derived from it;
    any other trip gives ``departure_at``.
    """

    vehicle_id: uuid.UUID
    origin: Point | None = None
    origin_hub_id: uuid.UUID | None = None
    destination: Point | None = None
    destination_hub_id: uuid.UUID | None = None
    # Required for a point; a hub end is named after the hub.
    origin_name: str | None = Field(default=None, max_length=120)
    destination_name: str | None = Field(default=None, max_length=120)
    departure_at: datetime | None = None
    arrive_by: datetime | None = None
    offered_seats: int = Field(ge=1, le=8)
    max_detour_minutes: int = Field(default=15, ge=0, le=120)
    # The evening run may invite matching passengers on the driver's behalf (ADR 0010).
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
    def validate_route_and_time(self) -> "TripCreateRequest":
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
        to_hub = self.destination_hub_id is not None
        if (self.arrive_by is not None) != to_hub or (self.departure_at is not None) == to_hub:
            raise ValueError("Trips to a hub need arrive_by, other trips need departure_at")
        _aware(self.departure_at, "Departure time must include a timezone offset")
        _aware(self.arrive_by, "Arrival time must include a timezone offset")
        return self


class TripResponse(BaseModel):
    id: uuid.UUID
    driver_id: uuid.UUID
    vehicle_id: uuid.UUID
    origin: Point
    destination: Point
    origin_name: str
    destination_name: str
    departure_at: datetime
    origin_hub_id: uuid.UUID | None = None
    destination_hub_id: uuid.UUID | None = None
    # Set exactly for trips to a hub: the driver is there by then at the latest.
    arrive_by: datetime | None = None
    offered_seats: int
    max_detour_minutes: int
    auto_invite: bool = True
    # Set for a trip created from the driver's regular schedule (ADR 0010).
    schedule_id: uuid.UUID | None = None
    status: TripStatus
    created_at: datetime


class RideQuery(BaseModel):
    """A passenger's ride: a search or a published request (ADR 0008).

    Each end is a point or a hub. A ride to a hub names the arrival deadline
    ``arrive_by``; any other ride names the desired pickup time.
    """

    pickup: Point | None = None
    pickup_hub_id: uuid.UUID | None = None
    dropoff: Point | None = None
    dropoff_hub_id: uuid.UUID | None = None
    desired_departure_at: datetime | None = None
    arrive_by: datetime | None = None
    requested_seats: int = Field(default=1, ge=1, le=8)
    # How long the passenger walks at most to a pickup on the driver's route and from
    # a dropoff on it (ADR 0009); 0 means the car comes to the passenger's own points.
    max_walk_minutes: Literal[0, 3, 5] = 5

    @model_validator(mode="after")
    def validate_route_and_time(self) -> "RideQuery":
        _one_end(self.pickup, self.pickup_hub_id)
        _one_end(self.dropoff, self.dropoff_hub_id)
        if (self.pickup is not None and self.pickup == self.dropoff) or (
            self.pickup_hub_id is not None and self.pickup_hub_id == self.dropoff_hub_id
        ):
            raise ValueError("Pickup and dropoff must differ")
        to_hub = self.dropoff_hub_id is not None
        if (self.arrive_by is not None) != to_hub or (
            self.desired_departure_at is not None
        ) == to_hub:
            raise ValueError("Rides to a hub need arrive_by, other rides need desired_departure_at")
        _aware(self.desired_departure_at, "Desired departure time must include a timezone offset")
        _aware(self.arrive_by, "Arrival time must include a timezone offset")
        return self


class TripSearchRequest(RideQuery):
    pass


class RouteGeometry(BaseModel):
    type: Literal["LineString"] = "LineString"
    coordinates: list[tuple[float, float]]


class RoadRoute(BaseModel):
    distance_m: float
    duration_seconds: float
    geometry: RouteGeometry


class TripSearchMatch(BaseModel):
    trip: TripResponse
    pickup_distance_m: float
    dropoff_distance_m: float
    # Rides with a pickup time: |driver's departure - desired pickup time|.
    departure_difference_minutes: float | None = None
    # Rides to a hub: how much earlier than the passenger's deadline the trip arrives.
    arrival_difference_minutes: float | None = None
    quality: Literal["preliminary", "road_checked"] = "preliminary"
    routing_checked: bool = False
    detour_minutes: float | None = None
    detour_distance_m: float | None = None
    pickup_eta_at: datetime | None = None
    pickup_time_difference_minutes: float | None = None
    driver_route: RoadRoute | None = None
    shared_route: RoadRoute | None = None
    # Road-checked only: where the driver picks the passenger up, and the walk there.
    # A pickup on the driver's route away from the passenger's point is a virtual stop.
    selected_pickup: Point | None = None
    pickup_walking_minutes: float | None = None


class TripSearchResponse(BaseModel):
    quality: Literal["preliminary", "road_checked", "mixed"] = "preliminary"
    routing_checked: bool = False
    items: list[TripSearchMatch]
    limit: int
    offset: int


class RoutePreviewRequest(BaseModel):
    origin: Point
    destination: Point
    pickup: Point
    dropoff: Point
    max_detour_minutes: int = Field(default=15, ge=0, le=120)

    @model_validator(mode="after")
    def validate_points(self) -> "RoutePreviewRequest":
        if self.origin == self.destination or self.pickup == self.dropoff:
            raise ValueError("Origin/destination and pickup/dropoff must differ")
        return self


class RoutePreviewResponse(BaseModel):
    quality: Literal["preliminary", "road_checked"]
    compatible: bool | None = None
    reason: Literal["router_unavailable", "no_route"] | None = None
    detour_minutes: float | None = None
    detour_distance_m: float | None = None
    pickup_duration_seconds: float | None = None
    driver_route: RoadRoute | None = None
    shared_route: RoadRoute | None = None


class SimpleRouteRequest(BaseModel):
    origin: Point
    destination: Point

    @model_validator(mode="after")
    def validate_points(self) -> "SimpleRouteRequest":
        if self.origin == self.destination:
            raise ValueError("Origin and destination must differ")
        return self


class SimpleRouteResponse(BaseModel):
    quality: Literal["preliminary", "road_checked"]
    reason: Literal["router_unavailable", "no_route"] | None = None
    route: RoadRoute | None = None
