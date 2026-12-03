import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.db.session import get_db
from app.models.user import User
from app.schemas.booking import BookingCreateRequest, BookingResponse
from app.services.bookings import (
    cancel_booking,
    confirm_booking,
    create_booking,
    get_booking,
    list_incoming_bookings,
    list_my_bookings,
    reject_booking,
)
from app.services.routing import RoutingProvider, get_routing_provider

router = APIRouter(prefix="/bookings")


@router.post("", response_model=BookingResponse, status_code=status.HTTP_201_CREATED)
def create(
    data: BookingCreateRequest,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
    provider: Annotated[RoutingProvider | None, Depends(get_routing_provider)],
) -> BookingResponse:
    return create_booking(db, user.id, data, provider)


@router.get("/me", response_model=list[BookingResponse])
def list_mine(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[BookingResponse]:
    return list_my_bookings(db, user.id, limit, offset)


@router.get("/incoming", response_model=list[BookingResponse])
def list_incoming(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    trip_id: uuid.UUID | None = None,
) -> list[BookingResponse]:
    return list_incoming_bookings(db, user.id, limit, offset, trip_id)


@router.get("/{booking_id}", response_model=BookingResponse)
def get_one(
    booking_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
) -> BookingResponse:
    return get_booking(db, booking_id, user.id)


@router.post(
    "/{booking_id}/confirm",
    response_model=BookingResponse,
    summary="Подтвердить бронь: водитель — заявку пассажира, пассажир — приглашение",
)
def confirm(
    booking_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
    provider: Annotated[RoutingProvider | None, Depends(get_routing_provider)],
) -> BookingResponse:
    return confirm_booking(db, booking_id, user.id, provider)


@router.post("/{booking_id}/reject", response_model=BookingResponse)
def reject(
    booking_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
) -> BookingResponse:
    return reject_booking(db, booking_id, user.id)


@router.post("/{booking_id}/cancel", response_model=BookingResponse)
def cancel(
    booking_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
) -> BookingResponse:
    return cancel_booking(db, booking_id, user.id)
