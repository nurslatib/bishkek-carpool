"""Import all models so Alembic sees their metadata."""

from app.models.booking import Booking
from app.models.evening import EveningResult, EveningRun
from app.models.hub import Hub
from app.models.notification import Notification
from app.models.passenger_request import PassengerRequest
from app.models.schedule import RideSchedule, TripSchedule
from app.models.trip import Trip
from app.models.user import User
from app.models.vehicle import Vehicle

__all__ = [
    "Booking",
    "EveningResult",
    "EveningRun",
    "Hub",
    "Notification",
    "PassengerRequest",
    "RideSchedule",
    "Trip",
    "TripSchedule",
    "User",
    "Vehicle",
]
