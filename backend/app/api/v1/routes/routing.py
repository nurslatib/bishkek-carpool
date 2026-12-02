from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.dependencies import get_current_user
from app.models.user import User
from app.schemas.trip import (
    RoutePreviewRequest,
    RoutePreviewResponse,
    SimpleRouteRequest,
    SimpleRouteResponse,
)
from app.services.routing import RoutingProvider, get_routing_provider, preview_route, simple_route

router = APIRouter(prefix="/routing")


@router.post("/preview", response_model=RoutePreviewResponse)
def preview(
    data: RoutePreviewRequest,
    _user: Annotated[User, Depends(get_current_user)],
    provider: Annotated[RoutingProvider | None, Depends(get_routing_provider)],
) -> RoutePreviewResponse:
    return preview_route(
        provider,
        data.origin,
        data.destination,
        data.pickup,
        data.dropoff,
        data.max_detour_minutes,
    )


@router.post("/route", response_model=SimpleRouteResponse)
def route(
    data: SimpleRouteRequest,
    _user: Annotated[User, Depends(get_current_user)],
    provider: Annotated[RoutingProvider | None, Depends(get_routing_provider)],
) -> SimpleRouteResponse:
    return simple_route(provider, data.origin, data.destination)
