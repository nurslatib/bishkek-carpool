import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.db.session import get_db
from app.models.user import User
from app.models.vehicle import Vehicle
from app.schemas.vehicle import VehicleData, VehicleResponse
from app.services.vehicles import create_vehicle, get_owned_vehicle, update_vehicle

router = APIRouter(prefix="/vehicles")


@router.post("", response_model=VehicleResponse, status_code=status.HTTP_201_CREATED)
def create(
    data: VehicleData,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
) -> Vehicle:
    return create_vehicle(db, user.id, data)


@router.get("", response_model=list[VehicleResponse])
def list_mine(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[Vehicle]:
    return list(
        db.scalars(
            select(Vehicle)
            .where(Vehicle.owner_id == user.id)
            .order_by(Vehicle.id)
            .limit(limit)
            .offset(offset)
        )
    )


@router.get("/{vehicle_id}", response_model=VehicleResponse)
def get_one(
    vehicle_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
) -> Vehicle:
    return get_owned_vehicle(db, vehicle_id, user.id)


@router.put("/{vehicle_id}", response_model=VehicleResponse)
def update(
    vehicle_id: uuid.UUID,
    data: VehicleData,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
) -> Vehicle:
    return update_vehicle(db, vehicle_id, user.id, data)
