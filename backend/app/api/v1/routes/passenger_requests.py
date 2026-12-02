import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.db.session import get_db
from app.models.user import User
from app.schemas.passenger_request import PassengerRequestCreate, PassengerRequestResponse
from app.services.passenger_requests import cancel_request, create_request, list_my_requests

router = APIRouter(prefix="/passenger-requests")


@router.post("", response_model=PassengerRequestResponse, status_code=status.HTTP_201_CREATED)
def create(
    data: PassengerRequestCreate,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
) -> PassengerRequestResponse:
    return create_request(db, user.id, data)


@router.get("/me", response_model=list[PassengerRequestResponse])
def list_mine(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
) -> list[PassengerRequestResponse]:
    return list_my_requests(db, user.id)


@router.post("/{request_id}/cancel", response_model=PassengerRequestResponse)
def cancel(
    request_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
) -> PassengerRequestResponse:
    return cancel_request(db, request_id, user.id)
