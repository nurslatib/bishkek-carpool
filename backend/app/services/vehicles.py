import uuid

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.trip import Trip, TripStatus
from app.models.vehicle import Vehicle
from app.schemas.vehicle import VehicleData


def get_owned_vehicle(db: Session, vehicle_id: uuid.UUID, owner_id: uuid.UUID) -> Vehicle:
    vehicle = db.scalar(
        select(Vehicle).where(Vehicle.id == vehicle_id, Vehicle.owner_id == owner_id)
    )
    if vehicle is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Vehicle not found")
    return vehicle


def create_vehicle(db: Session, owner_id: uuid.UUID, data: VehicleData) -> Vehicle:
    vehicle = Vehicle(owner_id=owner_id, **data.model_dump())
    db.add(vehicle)
    db.commit()
    db.refresh(vehicle)
    return vehicle


def update_vehicle(
    db: Session, vehicle_id: uuid.UUID, owner_id: uuid.UUID, data: VehicleData
) -> Vehicle:
    vehicle = db.scalar(
        select(Vehicle)
        .where(Vehicle.id == vehicle_id, Vehicle.owner_id == owner_id)
        .with_for_update()
    )
    if vehicle is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Vehicle not found")
    if data.passenger_seats < vehicle.passenger_seats:
        occupied = db.scalar(
            select(Trip.id)
            .where(
                Trip.vehicle_id == vehicle_id,
                Trip.status == TripStatus.ACTIVE,
                Trip.offered_seats > data.passenger_seats,
            )
            .limit(1)
        )
        if occupied is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, "Active trip offers more seats")
    for field, value in data.model_dump().items():
        setattr(vehicle, field, value)
    db.commit()
    db.refresh(vehicle)
    return vehicle
