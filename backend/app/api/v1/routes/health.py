from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.schemas.health import HealthResponse, ReadinessResponse
from app.schemas.trip import Point
from app.services.routing import (
    RoutingProvider,
    RoutingUnavailable,
    get_routing_provider,
    get_walking_provider,
)

router = APIRouter(prefix="/health")


@router.get("/live", response_model=HealthResponse, summary="Проверка процесса API")
def liveness() -> HealthResponse:
    return HealthResponse(status="ok")


@router.get("/ready", response_model=ReadinessResponse, summary="Проверка БД и PostGIS")
def readiness(db: Annotated[Session, Depends(get_db)]) -> ReadinessResponse:
    try:
        postgis_version = db.execute(text("SELECT PostGIS_Lib_Version()"))
        version = postgis_version.scalar_one()
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database or PostGIS is unavailable",
        ) from exc
    return ReadinessResponse(status="ok", database="ok", postgis_version=version)


@router.get("/routing", response_model=HealthResponse, summary="Проверка дорожного маршрутизатора")
def routing_readiness(
    provider: Annotated[RoutingProvider | None, Depends(get_routing_provider)],
) -> HealthResponse:
    if provider is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Router is not configured")
    try:
        route = provider.route(
            (
                Point(longitude=74.5966, latitude=42.8746),
                Point(longitude=74.6212, latitude=42.8463),
            )
        )
    except RoutingUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Router is unavailable") from exc
    if route is None or route.geometry is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Router has no usable route")
    return HealthResponse(status="ok")


@router.get("/walking", response_model=HealthResponse, summary="Walking router readiness")
def walking_readiness(
    provider: Annotated[RoutingProvider | None, Depends(get_walking_provider)],
) -> HealthResponse:
    if provider is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Walking router is not configured")
    try:
        route = provider.route(
            (
                Point(longitude=74.5966, latitude=42.8746),
                Point(longitude=74.5980, latitude=42.8740),
            )
        )
    except RoutingUnavailable as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Walking router is unavailable"
        ) from exc
    if route is None or route.geometry is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Walking router has no usable route"
        )
    return HealthResponse(status="ok")
