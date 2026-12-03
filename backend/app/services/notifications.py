"""Bot notifications about bookings (ADR 0007).

`notify` queues a row inside the caller's transaction, so a message exists exactly
when the booking change is committed. `deliver_due` sends queued rows; it runs in
a background thread of the API process (see `NotificationWorker`).
"""

import json
import logging
import threading
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from app.models.booking import Booking
from app.models.notification import Notification, NotificationKind, NotificationStatus
from app.models.trip import Trip
from app.models.user import User
from app.models.vehicle import Vehicle

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 5
FIRST_RETRY = timedelta(seconds=30)
BATCH_SIZE = 20
BISHKEK = ZoneInfo("Asia/Bishkek")
MONTHS = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)  # fmt: skip


def notify(db: Session, items: Iterable[tuple[uuid.UUID, uuid.UUID, NotificationKind]]) -> None:
    """Queue (booking_id, recipient_id, kind) for recipients reachable through Telegram."""
    items = list(items)
    if not items:
        return
    reachable = set(
        db.scalars(
            select(User.id).where(
                User.id.in_({recipient for _, recipient, _ in items}),
                User.telegram_user_id.is_not(None),
            )
        )
    )
    for booking_id, recipient, kind in items:
        if recipient in reachable:
            db.add(Notification(user_id=recipient, booking_id=booking_id, kind=kind))


class Delivery(Enum):
    SENT = "sent"
    RETRY = "retry"  # network trouble, rate limit, Telegram outage
    DROP = "drop"  # the bot cannot reach this chat; retrying will not help


class MessageSender(Protocol):
    def send(self, chat_id: int, text: str) -> Delivery: ...


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


class TelegramBotApi:
    """`sendMessage` of the Bot API. The URL holds the token: never log it."""

    def __init__(self, token: str, base_url: str, timeout: float, app_url: str = "") -> None:
        self._url = f"{base_url.rstrip('/')}/bot{token}/sendMessage"
        self._timeout = timeout
        self._app_url = app_url

    def send(self, chat_id: int, text: str) -> Delivery:
        payload: dict = {
            "chat_id": chat_id,
            "text": text,
            "link_preview_options": {"is_disabled": True},
        }
        if self._app_url:
            button = {"text": "Открыть приложение", "url": self._app_url}
            payload["reply_markup"] = {"inline_keyboard": [[button]]}
        request = Request(
            self._url,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        opener = build_opener(ProxyHandler({}), _NoRedirectHandler())
        try:
            with opener.open(request, timeout=self._timeout) as response:
                body = json.loads(response.read() or b"{}")
            return Delivery.SENT if body.get("ok") else Delivery.RETRY
        except HTTPError as exc:
            # 400: chat not found; 403: the user blocked the bot or never started it.
            return Delivery.DROP if exc.code in (400, 403) else Delivery.RETRY
        except (URLError, TimeoutError, OSError, ValueError):
            return Delivery.RETRY


@dataclass(frozen=True)
class _Context:
    chat_id: int
    passenger: str
    driver: str
    seats: int
    route: str
    when: str
    vehicle: str


def _when(moment: datetime) -> str:
    local = moment.astimezone(BISHKEK)
    return f"{local.day} {MONTHS[local.month - 1]} в {local:%H:%M}"


def _seats(count: int) -> str:
    tens, units = count % 100, count % 10
    if 10 < tens < 20 or units == 0 or units >= 5:
        return f"{count} мест"
    return f"{count} место" if units == 1 else f"{count} места"


def render(kind: str, c: _Context) -> str:
    trip = f"{c.route}, {c.when}"
    texts = {
        NotificationKind.BOOKING_REQUESTED: (
            f"🙋 {c.passenger} просит {_seats(c.seats)} в вашей поездке {trip}. "
            "Подтвердите или отклоните во вкладке «Мои поездки»."
        ),
        NotificationKind.INVITATION_RECEIVED: (
            f"🚗 {c.driver} приглашает вас в поездку {trip}. Машина: {c.vehicle}. "
            "Примите или отклоните во вкладке «Мои поездки»."
        ),
        NotificationKind.BOOKING_CONFIRMED: (
            f"✅ Поездка подтверждена: {trip}. Водитель {c.driver}, машина: {c.vehicle}."
        ),
        NotificationKind.INVITATION_ACCEPTED: f"✅ {c.passenger} едет с вами: {trip}.",
        NotificationKind.BOOKING_REJECTED: (
            f"Водитель не подтвердил поездку {trip}. Попробуйте найти другую."
        ),
        NotificationKind.INVITATION_DECLINED: (
            f"{c.passenger} отклоняет приглашение в поездку {trip}."
        ),
        NotificationKind.CANCELLED_BY_DRIVER: f"❌ Водитель отменил вашу бронь: {trip}.",
        NotificationKind.CANCELLED_BY_PASSENGER: (
            f"❌ {c.passenger} отменяет бронь в вашей поездке {trip}. Место снова свободно."
        ),
        NotificationKind.TRIP_CANCELLED: f"❌ Водитель отменил поездку {trip}.",
    }
    return texts[NotificationKind(kind)]


def _context(db: Session, notification: Notification) -> _Context | None:
    driver = aliased(User)
    passenger = aliased(User)
    recipient = aliased(User)
    row = db.execute(
        select(
            recipient.telegram_user_id,
            passenger.name,
            driver.name,
            Booking.requested_seats,
            Trip.origin_name,
            Trip.destination_name,
            Trip.departure_at,
            Vehicle.make_model,
            Vehicle.color,
        )
        .select_from(Booking)
        .join(Trip, Booking.trip_id == Trip.id)
        .join(driver, Trip.driver_id == driver.id)
        .join(passenger, Booking.passenger_id == passenger.id)
        .join(Vehicle, Trip.vehicle_id == Vehicle.id)
        .join(recipient, recipient.id == notification.user_id)
        .where(Booking.id == notification.booking_id)
    ).one_or_none()
    if row is None or row[0] is None:
        return None
    chat_id, passenger_name, driver_name, seats, origin, destination, departure, model, color = row
    return _Context(
        chat_id=chat_id,
        passenger=passenger_name,
        driver=driver_name,
        seats=seats,
        route=f"{origin} → {destination}",
        when=_when(departure),
        vehicle=f"{model}, {color.lower()}",
    )


def deliver_due(db: Session, sender: MessageSender, now: datetime | None = None) -> int:
    """Send one batch of due notifications; returns how many were handled."""
    now = now or datetime.now(UTC)
    due = db.scalars(
        select(Notification)
        .where(
            Notification.status == NotificationStatus.PENDING,
            Notification.next_attempt_at <= now,
        )
        .order_by(Notification.next_attempt_at, Notification.id)
        .limit(BATCH_SIZE)
        # Another API process sends the rows it has locked; skip them.
        .with_for_update(skip_locked=True)
    ).all()
    for notification in due:
        context = _context(db, notification)
        result = (
            Delivery.DROP
            if context is None
            else sender.send(context.chat_id, render(notification.kind, context))
        )
        if result is Delivery.SENT:
            notification.status = NotificationStatus.SENT
            notification.sent_at = now
            continue
        notification.attempts += 1
        if result is Delivery.DROP or notification.attempts >= MAX_ATTEMPTS:
            notification.status = NotificationStatus.FAILED
            logger.warning("Notification %s of kind %s failed", notification.id, notification.kind)
        else:
            notification.next_attempt_at = now + FIRST_RETRY * 2 ** (notification.attempts - 1)
    db.commit()
    return len(due)


class NotificationWorker:
    """Background thread of the API process that drains the notification queue."""

    def __init__(
        self, session_factory: Callable[[], Session], sender: MessageSender, interval: float
    ) -> None:
        self._session_factory = session_factory
        self._sender = sender
        self._interval = interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="notifications", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=self._interval + 30)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                with self._session_factory() as db:
                    handled = deliver_due(db, self._sender)
            except Exception:
                logger.exception("Notification delivery failed")
                handled = 0
            # A full batch means more may be waiting.
            if handled < BATCH_SIZE:
                self._stop.wait(self._interval)
