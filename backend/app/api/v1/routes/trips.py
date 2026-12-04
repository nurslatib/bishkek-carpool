import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.db.session import get_db
from app.models.user import User
from app.schemas.booking import BookingResponse, InvitationCreateRequest
from app.schemas.passenger_request import PassengerMatchResponse
from app.schemas.trip import TripCreateRequest, TripResponse, TripSearchRequest, TripSearchResponse
from app.services.bookings import create_invitation
from app.services.matching import search_trips
from app.services.passenger_requests import find_passengers
from app.services.routing import RoutingProvider, get_routing_provider, get_walking_provider
from app.services.trips import cancel_trip, create_trip, get_trip, list_my_trips

router = APIRouter(prefix="/trips")


@router.post("", response_model=TripResponse, status_code=status.HTTP_201_CREATED)
def create(
    data: TripCreateRequest,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
    provider: Annotated[RoutingProvider | None, Depends(get_routing_provider)],
) -> TripResponse:
    return create_trip(db, user.id, data, provider)


@router.get("/me", response_model=list[TripResponse])
def list_mine(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[TripResponse]:
    return list_my_trips(db, user.id, limit, offset)


@router.post("/search", response_model=TripSearchResponse)
def search(
    data: TripSearchRequest,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
    provider: Annotated[RoutingProvider | None, Depends(get_routing_provider)],
    walking_provider: Annotated[RoutingProvider | None, Depends(get_walking_provider)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> TripSearchResponse:
    return search_trips(db, user.id, data, limit, offset, provider, walking_provider)


@router.get("/{trip_id}/passengers", response_model=PassengerMatchResponse)
def passengers(
    trip_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
    provider: Annotated[RoutingProvider | None, Depends(get_routing_provider)],
    walking_provider: Annotated[RoutingProvider | None, Depends(get_walking_provider)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PassengerMatchResponse:
    return find_passengers(db, trip_id, user.id, provider, walking_provider, limit, offset)


@router.post(
    "/{trip_id}/invitations",
    response_model=BookingResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Пригласить пассажира по его заявке; решение за пассажиром",
)
def invite(
    trip_id: uuid.UUID,
    data: InvitationCreateRequest,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
    provider: Annotated[RoutingProvider | None, Depends(get_routing_provider)],
    walking_provider: Annotated[RoutingProvider | None, Depends(get_walking_provider)],
) -> BookingResponse:
    return create_invitation(db, trip_id, user.id, data, provider, walking_provider)


@router.get("/{trip_id}", response_model=TripResponse)
def get_one(
    trip_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
) -> TripResponse:
    return get_trip(db, trip_id, user.id)


@router.post("/{trip_id}/cancel", response_model=TripResponse)
def cancel(
    trip_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
) -> TripResponse:
    return cancel_trip(db, trip_id, user.id)
