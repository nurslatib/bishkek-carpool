import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.models.trip import TripStatus


class Point(BaseModel):
    longitude: float = Field(ge=-180, le=180)
    latitude: float = Field(ge=-90, le=90)


class TripCreateRequest(BaseModel):
    vehicle_id: uuid.UUID
    origin: Point
    destination: Point
    origin_name: str = Field(min_length=2, max_length=120)
    destination_name: str = Field(min_length=2, max_length=120)
    departure_at: datetime
    offered_seats: int = Field(ge=1, le=8)
    max_detour_minutes: int = Field(default=15, ge=0, le=120)

    @field_validator("origin_name", "destination_name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Point name must contain at least two characters")
        return cleaned

    @model_validator(mode="after")
    def validate_route_and_time(self) -> "TripCreateRequest":
        if self.origin == self.destination:
            raise ValueError("Origin and destination must differ")
        if self.departure_at.tzinfo is None or self.departure_at.utcoffset() is None:
            raise ValueError("Departure time must include a timezone offset")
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
    offered_seats: int
    max_detour_minutes: int
    status: TripStatus
    created_at: datetime


class TripSearchRequest(BaseModel):
    pickup: Point
    dropoff: Point
    desired_departure_at: datetime
    requested_seats: int = Field(default=1, ge=1, le=8)

    @model_validator(mode="after")
    def validate_route_and_time(self) -> "TripSearchRequest":
        if self.pickup == self.dropoff:
            raise ValueError("Pickup and dropoff must differ")
        if (
            self.desired_departure_at.tzinfo is None
            or self.desired_departure_at.utcoffset() is None
        ):
            raise ValueError("Desired departure time must include a timezone offset")
        return self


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
    departure_difference_minutes: float
    quality: Literal["preliminary", "road_checked"] = "preliminary"
    routing_checked: bool = False
    detour_minutes: float | None = None
    detour_distance_m: float | None = None
    pickup_eta_at: datetime | None = None
    pickup_time_difference_minutes: float | None = None
    driver_route: RoadRoute | None = None
    shared_route: RoadRoute | None = None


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
