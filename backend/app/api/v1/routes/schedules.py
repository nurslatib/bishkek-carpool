import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.db.session import get_db
from app.models.schedule import ScheduleStatus
from app.models.user import User
from app.schemas.schedule import (
    RideScheduleCreate,
    RideScheduleResponse,
    TripScheduleCreate,
    TripScheduleResponse,
)
from app.services.routing import RoutingProvider, get_routing_provider
from app.services.schedules import (
    create_ride_schedule,
    create_trip_schedule,
    delete_ride_schedule,
    delete_trip_schedule,
    list_ride_schedules,
    list_trip_schedules,
    set_ride_schedule_status,
    set_trip_schedule_status,
)

router = APIRouter()

DbSession = Annotated[Session, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]
Router = Annotated[RoutingProvider | None, Depends(get_routing_provider)]


@router.post(
    "/trip-schedules",
    response_model=TripScheduleResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Регулярная поездка водителя: одно направление по дням недели",
)
def create_trip_schedule_route(
    data: TripScheduleCreate, db: DbSession, user: CurrentUser, provider: Router
) -> TripScheduleResponse:
    return create_trip_schedule(db, user.id, data, provider)


@router.get("/trip-schedules/me", response_model=list[TripScheduleResponse])
def list_trip_schedules_route(db: DbSession, user: CurrentUser) -> list[TripScheduleResponse]:
    return list_trip_schedules(db, user.id)


@router.post("/trip-schedules/{schedule_id}/pause", response_model=TripScheduleResponse)
def pause_trip_schedule(
    schedule_id: uuid.UUID, db: DbSession, user: CurrentUser, provider: Router
) -> TripScheduleResponse:
    return set_trip_schedule_status(db, schedule_id, user.id, ScheduleStatus.PAUSED, provider)


@router.post("/trip-schedules/{schedule_id}/resume", response_model=TripScheduleResponse)
def resume_trip_schedule(
    schedule_id: uuid.UUID, db: DbSession, user: CurrentUser, provider: Router
) -> TripScheduleResponse:
    return set_trip_schedule_status(db, schedule_id, user.id, ScheduleStatus.ACTIVE, provider)


@router.delete("/trip-schedules/{schedule_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_trip_schedule_route(
    schedule_id: uuid.UUID, db: DbSession, user: CurrentUser
) -> Response:
    delete_trip_schedule(db, schedule_id, user.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/ride-schedules",
    response_model=RideScheduleResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Регулярная поездка пассажира: одно направление по дням недели",
)
def create_ride_schedule_route(
    data: RideScheduleCreate, db: DbSession, user: CurrentUser
) -> RideScheduleResponse:
    return create_ride_schedule(db, user.id, data)


@router.get("/ride-schedules/me", response_model=list[RideScheduleResponse])
def list_ride_schedules_route(db: DbSession, user: CurrentUser) -> list[RideScheduleResponse]:
    return list_ride_schedules(db, user.id)


@router.post("/ride-schedules/{schedule_id}/pause", response_model=RideScheduleResponse)
def pause_ride_schedule(
    schedule_id: uuid.UUID, db: DbSession, user: CurrentUser
) -> RideScheduleResponse:
    return set_ride_schedule_status(db, schedule_id, user.id, ScheduleStatus.PAUSED)


@router.post("/ride-schedules/{schedule_id}/resume", response_model=RideScheduleResponse)
def resume_ride_schedule(
    schedule_id: uuid.UUID, db: DbSession, user: CurrentUser
) -> RideScheduleResponse:
    return set_ride_schedule_status(db, schedule_id, user.id, ScheduleStatus.ACTIVE)


@router.delete("/ride-schedules/{schedule_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_ride_schedule_route(
    schedule_id: uuid.UUID, db: DbSession, user: CurrentUser
) -> Response:
    delete_ride_schedule(db, schedule_id, user.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
