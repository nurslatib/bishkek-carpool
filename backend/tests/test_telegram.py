"""Telegram Mini App sign-in and bot notifications (ADR 0007)."""

import json
import threading
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.testclient import TestClient
from test_stage5_integration import (
    LinearCarProvider,
    NoFootProvider,
    create_trip,
    register_and_login,
)

from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.main import app
from app.models.notification import Notification, NotificationKind, NotificationStatus
from app.services.notifications import (
    MAX_ATTEMPTS,
    Delivery,
    TelegramBotApi,
    _Context,
    _seats,
    deliver_due,
    render,
)
from app.services.routing import get_routing_provider, get_walking_provider
from app.services.telegram_auth import sign_init_data, verify_init_data

TOKEN = "123456789:" + "A" * 35
NOW = datetime(2026, 12, 3, 8, 0, tzinfo=UTC)
DAY = timedelta(days=1)


def init_data(
    user: dict | None = None,
    *,
    signed_at: datetime = NOW,
    token: str = TOKEN,
    **extra: str,
) -> str:
    fields = {
        "auth_date": str(int(signed_at.timestamp())),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps(
            user or {"id": 42, "first_name": "Азамат", "username": "azamat"},
            ensure_ascii=False,
            separators=(",", ":"),
        ),
        **extra,
    }
    return urlencode({**fields, "hash": sign_init_data(fields, token)})


# --- Signature of the launch data ---------------------------------------------------


def test_genuine_init_data_gives_the_telegram_user() -> None:
    identity = verify_init_data(init_data(), TOKEN, DAY, NOW)
    assert identity is not None
    assert (identity.id, identity.name, identity.username) == (42, "Азамат", "azamat")
    # Newer clients add an Ed25519 `signature`; it is part of the HMAC-signed fields.
    assert verify_init_data(init_data(signature="c2lnbmF0dXJl"), TOKEN, DAY, NOW) is not None


def test_forged_or_stale_init_data_is_refused() -> None:
    genuine = init_data()
    forged = genuine.replace("%22id%22%3A42", "%22id%22%3A43")
    assert forged != genuine
    assert verify_init_data(forged, TOKEN, DAY, NOW) is None
    assert verify_init_data(init_data(token="987654321:" + "B" * 35), TOKEN, DAY, NOW) is None
    assert verify_init_data(init_data(signed_at=NOW - 2 * DAY), TOKEN, DAY, NOW) is None
    assert (
        verify_init_data(init_data(signed_at=NOW + timedelta(minutes=5)), TOKEN, DAY, NOW) is None
    )
    assert verify_init_data(genuine.replace("hash=", "hush="), TOKEN, DAY, NOW) is None
    assert verify_init_data(genuine + "&auth_date=1", TOKEN, DAY, NOW) is None
    assert verify_init_data("not init data", TOKEN, DAY, NOW) is None
    assert verify_init_data("", TOKEN, DAY, NOW) is None


def test_signed_but_unusable_user_is_refused() -> None:
    for user in ({"first_name": "Без id"}, {"id": "42"}, {"id": True}, {"id": -5}):
        assert verify_init_data(init_data(user), TOKEN, DAY, NOW) is None


def test_name_falls_back_and_fits_the_column() -> None:
    nameless = verify_init_data(init_data({"id": 7, "first_name": " "}), TOKEN, DAY, NOW)
    assert nameless is not None
    assert (nameless.name, nameless.username) == ("Пользователь Telegram", None)
    long = verify_init_data(
        init_data({"id": 8, "first_name": "А" * 80, "last_name": "Б" * 80}), TOKEN, DAY, NOW
    )
    assert long is not None and len(long.name) == 100


# --- Message texts and the Bot API --------------------------------------------------


def test_every_notification_kind_has_a_text_without_coordinates() -> None:
    context = _Context(
        chat_id=1,
        passenger="Айгерим",
        driver="Азамат",
        seats=2,
        route="Джал → Восток-5",
        when="3 декабря в 08:30",
        vehicle="Toyota Prius, белый",
    )
    for kind in set(NotificationKind) - {NotificationKind.EVENING_SUMMARY}:
        text = render(kind, context)
        assert "Джал → Восток-5, 3 декабря в 08:30" in text
        assert "74." not in text and "42." not in text
    assert "2 места" in render(NotificationKind.BOOKING_REQUESTED, context)
    assert [_seats(n) for n in (1, 2, 5, 11, 21)] == [
        "1 место",
        "2 места",
        "5 мест",
        "11 мест",
        "21 место",
    ]


class FakeBotApi(BaseHTTPRequestHandler):
    replies: list[tuple[int, dict]] = []
    received: list[tuple[str, dict]] = []

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeBotApi.received.append((self.path, body))
        code, reply = FakeBotApi.replies.pop(0)
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(reply).encode())

    def log_message(self, *args) -> None:
        pass


@pytest.fixture
def bot_api() -> Iterator[str]:
    server = HTTPServer(("127.0.0.1", 0), FakeBotApi)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    FakeBotApi.replies, FakeBotApi.received = [], []
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()


def test_bot_api_outcomes_map_to_send_retry_or_drop(bot_api: str) -> None:
    api = TelegramBotApi(TOKEN, bot_api, timeout=2, app_url="https://t.me/example_bot/app")
    FakeBotApi.replies = [
        (200, {"ok": True}),
        (403, {"ok": False}),
        (400, {"ok": False}),
        (429, {"ok": False}),
        (502, {"ok": False}),
    ]
    assert api.send(1001, "Привет") is Delivery.SENT
    path, body = FakeBotApi.received[0]
    assert path == f"/bot{TOKEN}/sendMessage"
    assert (body["chat_id"], body["text"]) == (1001, "Привет")
    assert body["reply_markup"]["inline_keyboard"][0][0]["url"] == "https://t.me/example_bot/app"
    assert api.send(1001, "x") is Delivery.DROP  # blocked the bot
    assert api.send(1001, "x") is Delivery.DROP  # chat not found
    assert api.send(1001, "x") is Delivery.RETRY  # rate limited
    assert api.send(1001, "x") is Delivery.RETRY  # Telegram outage
    unreachable = TelegramBotApi(TOKEN, "http://127.0.0.1:9", timeout=0.5)
    assert unreachable.send(1001, "x") is Delivery.RETRY


# --- Sign-in and notifications on PostGIS --------------------------------------------


@pytest.fixture
def telegram_client(db_client: TestClient) -> TestClient:
    app.dependency_overrides[get_settings] = lambda: Settings(telegram_bot_token=TOKEN)
    return db_client


def telegram_login(client: TestClient, user: dict) -> dict[str, str]:
    response = client.post(
        "/api/v1/auth/telegram", json={"init_data": init_data(user, signed_at=datetime.now(UTC))}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.mark.integration
def test_telegram_login_creates_one_account_per_telegram_user(db_client: TestClient) -> None:
    fresh = init_data({"id": 501, "first_name": "Азамат"}, signed_at=datetime.now(UTC))
    # No bot token: the server cannot check the signature, so it does not try.
    response = db_client.post("/api/v1/auth/telegram", json={"init_data": fresh})
    assert response.status_code == 503

    app.dependency_overrides[get_settings] = lambda: Settings(telegram_bot_token=TOKEN)
    forged = fresh.replace("%22id%22%3A501", "%22id%22%3A502")
    assert db_client.post("/api/v1/auth/telegram", json={"init_data": forged}).status_code == 401

    first = telegram_login(db_client, {"id": 501, "first_name": "Азамат", "username": "azamat"})
    me = db_client.get("/api/v1/auth/me", headers=first).json()
    assert (me["name"], me["email"]) == ("Азамат", None)

    again = telegram_login(db_client, {"id": 501, "first_name": "Азамат", "last_name": "Б."})
    assert db_client.get("/api/v1/auth/me", headers=again).json() == {**me, "name": "Азамат Б."}
    # A Telegram account has no password to sign in with.
    login = db_client.post("/api/v1/auth/login", json={"email": "x@example.com", "password": "x"})
    assert login.status_code == 401


def rolled_back_session() -> Iterator[Session]:
    """A session on the test's rolled-back transaction, as the API itself gets."""
    return app.dependency_overrides[get_db]()


@pytest.mark.integration
def test_booking_events_notify_participants_reachable_in_telegram(
    telegram_client: TestClient,
) -> None:
    client = telegram_client
    driver = telegram_login(client, {"id": 601, "first_name": "Азамат", "username": "azamat"})
    rider = telegram_login(client, {"id": 602, "first_name": "Айгерим", "username": "aigerim"})
    _, by_email = register_and_login(client, "notify-email@example.com")
    ids = {
        name: client.get("/api/v1/auth/me", headers=headers).json()["id"]
        for name, headers in (("driver", driver), ("rider", rider))
    }
    departure = datetime.now(ZoneInfo("Asia/Bishkek")) + timedelta(days=1)
    origin, destination = (
        {"longitude": 74.57, "latitude": 42.87},
        {"longitude": 74.64, "latitude": 42.87},
    )
    trip = create_trip(
        client, driver, seats=3, origin=origin, destination=destination, departure=departure
    )
    ride = {"trip_id": trip, "pickup": origin, "dropoff": destination, "requested_seats": 1}

    def book(headers: dict[str, str]) -> dict:
        response = client.post("/api/v1/bookings", headers=headers, json=ride)
        assert response.status_code == 201, response.text
        return response.json()

    def act(booking: dict, action: str, headers: dict[str, str]) -> dict:
        response = client.post(f"/api/v1/bookings/{booking['id']}/{action}", headers=headers)
        assert response.status_code == 200, response.text
        return response.json()

    session_iter = rolled_back_session()
    db = next(session_iter)

    def queued() -> Counter[tuple[str, str]]:
        # The test runs in one transaction, so every row has the same created_at:
        # compare what is queued as a multiset rather than in order.
        db.expire_all()
        names = {value: key for key, value in ids.items()}
        rows = db.scalars(select(Notification))
        return Counter((names[str(row.user_id)], row.kind) for row in rows)

    requested = ("driver", NotificationKind.BOOKING_REQUESTED)
    first = book(rider)
    second = book(by_email)
    assert queued() == Counter({requested: 2})
    assert first["trip"]["driver_telegram_username"] is None  # not confirmed yet

    confirmed = act(first, "confirm", driver)
    assert confirmed["trip"]["driver_telegram_username"] == "azamat"
    assert confirmed["passenger_telegram_username"] == "aigerim"
    act(second, "reject", driver)  # the passenger has no Telegram: nothing to queue
    assert queued() == Counter({requested: 2, ("rider", NotificationKind.BOOKING_CONFIRMED): 1})

    # Withdrawing one's own pending request tells the driver nothing new.
    before = queued()
    act(book(by_email), "cancel", by_email)
    assert queued() - before == Counter({requested: 1})

    before = queued()
    assert client.post(f"/api/v1/trips/{trip}/cancel", headers=driver).status_code == 200
    assert queued() - before == Counter({("rider", NotificationKind.TRIP_CANCELLED): 1})

    sent: list[tuple[int, str]] = []

    class Recorder:
        def send(self, chat_id: int, text: str, buttons=()) -> Delivery:
            sent.append((chat_id, text))
            return Delivery.SENT

    assert deliver_due(db, Recorder()) == 5
    assert Counter(chat for chat, _ in sent) == Counter({601: 3, 602: 2})
    assert any("Айгерим просит 1 место в вашей поездке Start → End" in text for _, text in sent)
    assert all("74." not in text for _, text in sent)
    db.expire_all()
    statuses = set(db.scalars(select(Notification.status)))
    assert statuses == {NotificationStatus.SENT}
    assert deliver_due(db, Recorder()) == 0
    session_iter.close()


@pytest.mark.integration
def test_failed_deliveries_retry_with_backoff_then_give_up(telegram_client: TestClient) -> None:
    client = telegram_client
    driver = telegram_login(client, {"id": 701, "first_name": "Водитель"})
    rider = telegram_login(client, {"id": 702, "first_name": "Пассажир"})
    departure = datetime.now(ZoneInfo("Asia/Bishkek")) + timedelta(days=1)
    origin, destination = (
        {"longitude": 74.57, "latitude": 42.87},
        {"longitude": 74.64, "latitude": 42.87},
    )
    trip = create_trip(
        client, driver, seats=2, origin=origin, destination=destination, departure=departure
    )
    for _ in range(2):
        booking = client.post(
            "/api/v1/bookings",
            headers=rider,
            json={"trip_id": trip, "pickup": origin, "dropoff": destination},
        ).json()
        client.post(f"/api/v1/bookings/{booking['id']}/cancel", headers=driver)
    # Two requests to the driver, two cancellations to the passenger.
    session_iter = rolled_back_session()
    db = next(session_iter)

    class Flaky:
        def send(self, chat_id: int, text: str, buttons=()) -> Delivery:
            return Delivery.DROP if chat_id == 702 else Delivery.RETRY

    now = datetime.now(UTC)
    assert deliver_due(db, Flaky(), now) == 4
    db.expire_all()
    rows = db.scalars(select(Notification)).all()
    dropped = [row for row in rows if row.status == NotificationStatus.FAILED]
    waiting = [row for row in rows if row.status == NotificationStatus.PENDING]
    assert len(dropped) == 2 and all(row.attempts == 1 for row in dropped)
    assert len(waiting) == 2 and all(row.next_attempt_at > now for row in waiting)
    assert deliver_due(db, Flaky(), now) == 0  # not due yet

    moment = now
    for _ in range(MAX_ATTEMPTS - 1):
        moment += timedelta(days=1)
        assert deliver_due(db, Flaky(), moment) == 2
    db.expire_all()
    assert set(db.scalars(select(Notification.status))) == {NotificationStatus.FAILED}
    session_iter.close()


@pytest.mark.integration
def test_invitation_events_notify_driver_and_passenger(telegram_client: TestClient) -> None:
    client = telegram_client
    app.dependency_overrides[get_routing_provider] = LinearCarProvider
    app.dependency_overrides[get_walking_provider] = NoFootProvider
    drivers = [
        telegram_login(client, {"id": 801 + index, "first_name": f"Водитель {index}"})
        for index in range(2)
    ]
    passenger = telegram_login(client, {"id": 811, "first_name": "Пассажир"})
    departure = datetime.now(ZoneInfo("Asia/Bishkek")) + timedelta(days=3)
    route = {
        "origin": {"longitude": 74.57, "latitude": 42.87},
        "destination": {"longitude": 74.64, "latitude": 42.87},
        "departure": departure,
    }
    trips = [create_trip(client, headers, seats=2, **route) for headers in drivers]
    request = client.post(
        "/api/v1/passenger-requests",
        headers=passenger,
        json={
            "pickup": {"longitude": 74.595, "latitude": 42.87},
            "dropoff": {"longitude": 74.61, "latitude": 42.87},
            "desired_departure_at": (departure + timedelta(minutes=5)).isoformat(),
        },
    ).json()
    invitations = []
    for trip, headers in zip(trips, drivers, strict=True):
        response = client.post(
            f"/api/v1/trips/{trip}/invitations",
            headers=headers,
            json={"passenger_request_id": request["id"]},
        )
        assert response.status_code == 201, response.text
        invitations.append(response.json())
    accepted = client.post(f"/api/v1/bookings/{invitations[0]['id']}/confirm", headers=passenger)
    assert accepted.status_code == 200, accepted.text
    cancelled = client.post(f"/api/v1/passenger-requests/{request['id']}/cancel", headers=passenger)
    assert cancelled.status_code == 200, cancelled.text

    session_iter = rolled_back_session()
    db = next(session_iter)
    rows = db.scalars(select(Notification))
    by_booking = Counter((str(row.booking_id), row.kind) for row in rows)
    first, second = (invitation["id"] for invitation in invitations)
    assert by_booking == Counter(
        [
            (first, NotificationKind.INVITATION_RECEIVED),
            (second, NotificationKind.INVITATION_RECEIVED),
            # Accepting the first invitation withdraws the second one…
            (second, NotificationKind.INVITATION_DECLINED),
            (first, NotificationKind.INVITATION_ACCEPTED),
            # …and cancelling the request ends the ride it was matched to.
            (first, NotificationKind.CANCELLED_BY_PASSENGER),
        ]
    )
    session_iter.close()
