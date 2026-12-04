from fastapi import APIRouter

from app.api.v1.routes import (
    auth,
    bookings,
    health,
    hubs,
    passenger_requests,
    routing,
    schedules,
    trips,
    vehicles,
)

api_router = APIRouter()
api_router.include_router(health.router, tags=["health"])
api_router.include_router(auth.router, tags=["auth"])
api_router.include_router(vehicles.router, tags=["vehicles"])
api_router.include_router(hubs.router, tags=["hubs"])
api_router.include_router(trips.router, tags=["trips"])
api_router.include_router(passenger_requests.router, tags=["passenger-requests"])
api_router.include_router(routing.router, tags=["routing"])
api_router.include_router(bookings.router, tags=["bookings"])
api_router.include_router(schedules.router, tags=["schedules"])
