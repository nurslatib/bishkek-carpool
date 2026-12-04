"""Regular schedules and the evening batch matching (ADR 0010).

Rides are planned on a day two days ahead in Bishkek, so the tests do not depend
on the hour they run at. All roads are ``LinearCarProvider`` straight lines: the
drivers go east along 42.85°N and the passengers wait on that road.
"""

import uuid
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, date, datetime, time, timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from starlette.testclient import TestClient
from test_stage5_integration import LinearCarProvider, create_trip, register_and_login
from test_telegram import TOKEN, FakeBotApi, bot_api, rolled_back_session  # noqa: F401
from test_virtual_stops import walking

from app.main import app
from app.models.booking import Booking, BookingStatus
from app.models.evening import EveningResult, EveningRun
from app.models.notification import Notification, NotificationKind
from app.models.passenger_request import PassengerRequest
from app.models.schedule import TripSchedule
from app.models.trip import Trip
from app.models.user import User
from app.schemas.schedule import RideScheduleCreate
from app.services.evening import evening_due, expire_invitations, run_evening
from app.services.notifications import (
    BISHKEK,
    Button,
    Delivery,
    TelegramBotApi,
    _Summary,
    deliver_due,
    render_summary,
)
from app.services.routing import get_routing_provider, get_walking_provider
from app.services.schedules import create_rides, due_days, local_date, local_moment, next_at

START = {"longitude": 74.55, "latitude": 42.85}
END = {"longitude": 74.65, "latitude": 42.85}
STOPS = [{"longitude": 74.57 + 0.01 * i, "latitude": 42.85} for i in range(3)]
DROPOFF = {"longitude": 74.63, "latitude": 42.85}
# Another road, 5 km north: none of the passengers above fits it.
NORTH_START = {"longitude": 74.55, "latitude": 42.90}
NORTH_END = {"longitude": 74.65, "latitude": 42.90}


# --- Bishkek calendar, without a database -------------------------------------------


def test_the_evening_run_follows_bishkek_time_not_utc() -> None:
    # 13:59 UTC is 19:59 in Bishkek: not yet the evening.
    before = datetime(2026, 12, 6, 13, 59, tzinfo=UTC)
    assert evening_due(before) is None
    assert due_days(before) == [date(2026, 12, 6)]
    at_eight = datetime(2026, 12, 6, 14, 0, tzinfo=UTC)
    assert evening_due(at_eight) == date(2026, 12, 7)
    assert due_days(at_eight) == [date(2026, 12, 6), date(2026, 12, 7)]
    # 19:00 UTC is already 01:00 of the next day in Bishkek.
    after_midnight = datetime(2026, 12, 6, 19, 0, tzinfo=UTC)
    assert local_date(after_midnight) == date(2026, 12, 7)
    assert evening_due(after_midnight) is None
    assert local_moment(date(2026, 12, 7), time(8, 0)) == datetime(2026, 12, 7, 2, 0, tzinfo=UTC)


def test_next_ride_of_a_schedule_skips_other_weekdays_and_the_end_date() -> None:
    sunday_noon = datetime(2026, 12, 6, 12, 0, tzinfo=BISHKEK)
    mondays = TripSchedule(weekdays=[1], local_time=time(8, 0), status="active")
    assert next_at(mondays, sunday_noon) == datetime(2026, 12, 7, 8, 0, tzinfo=BISHKEK)
    sundays = TripSchedule(weekdays=[7], local_time=time(8, 0), status="active")
    # This Sunday's ride has left; the next is a week later.
    assert next_at(sundays, sunday_noon) == datetime(2026, 12, 13, 8, 0, tzinfo=BISHKEK)
    ended = TripSchedule(
        weekdays=[1], local_time=time(8, 0), status="active", valid_until=date(2026, 12, 6)
    )
    assert next_at(ended, sunday_noon) is None
    paused = TripSchedule(weekdays=[1], local_time=time(8, 0), status="paused")
    assert next_at(paused, sunday_noon) is None


def test_schedule_input_is_local_time_on_iso_weekdays() -> None:
    ride = {"pickup": STOPS[0], "dropoff": DROPOFF, "local_time": "08:30:45"}
    parsed = RideScheduleCreate(**ride, weekdays=[5, 1, 5])
    assert (parsed.weekdays, parsed.local_time) == ([1, 5], time(8, 30))
    for weekdays in ([], [0], [8]):
        with pytest.raises(ValidationError):
            RideScheduleCreate(**ride, weekdays=weekdays)
    with pytest.raises(ValidationError):
        RideScheduleCreate(**{**ride, "local_time": "08:30+06:00"}, weekdays=[1])


def test_bot_buttons_open_the_mini_app_with_the_action(bot_api: str) -> None:  # noqa: F811
    api = TelegramBotApi(TOKEN, bot_api, timeout=2, app_url="https://example.org/app?x=1")
    FakeBotApi.replies = [(200, {"ok": True})]
    assert api.send(1, "Сводка", (Button("Отменить поездку", "cancel_trip=abc"),)) is (
        Delivery.SENT
    )
    keyboard = FakeBotApi.received[0][1]["reply_markup"]["inline_keyboard"]
    assert keyboard[0][0] == {
        "text": "Отменить поездку",
        "web_app": {"url": "https://example.org/app?x=1&cancel_trip=abc"},
    }
    assert keyboard[1][0]["url"] == "https://example.org/app?x=1"


def test_evening_summary_tells_the_driver_what_happened() -> None:
    def summary(**fields) -> str:
        base = {"route": "Джал → КРСУ", "when": "7 декабря в 08:00", "auto_invite": True}
        return render_summary(
            _Summary(**{**base, "proposed": 0, "invited": (), "expires": None, **fields})
        )

    invited = summary(proposed=2, invited=("Айгерим", "Бакыт"), expires="23:00")
    assert "Приглашения отправлены: Айгерим, Бакыт." in invited
    assert "Ждём ответа до 23:00" in invited
    manual = summary(auto_invite=False, proposed=2)
    assert "Подходящих попутчиков: 2" in manual and "Найти пассажиров" in manual
    assert "Попутчиков пока нет" in summary()
    for text in (invited, manual, summary()):
        assert text.startswith("🗓 Вечерний подбор на поездку Джал → КРСУ, 7 декабря в 08:00.")
        assert "отмените поездку" in text


# --- On PostGIS ------------------------------------------------------------------------


@pytest.fixture
def evening(db_client: TestClient) -> Iterator[tuple[TestClient, Session, date]]:
    app.dependency_overrides[get_routing_provider] = LinearCarProvider
    app.dependency_overrides[get_walking_provider] = walking(120)
    session_iter = rolled_back_session()
    db = next(session_iter)
    day = local_date(datetime.now(UTC)) + timedelta(days=2)
    yield db_client, db, day
    session_iter.close()


def at(day: date, hours: int, minutes: int = 0) -> datetime:
    return local_moment(day, time(hours, minutes))


def vehicle(client: TestClient, headers, seats: int) -> str:
    response = client.post(
        "/api/v1/vehicles",
        headers=headers,
        json={"make_model": "Honda Fit", "color": "Blue", "passenger_seats": seats},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def request(client: TestClient, headers, pickup: dict, moment: datetime) -> str:
    response = client.post(
        "/api/v1/passenger-requests",
        headers=headers,
        json={"pickup": pickup, "dropoff": DROPOFF, "desired_departure_at": moment.isoformat()},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def in_telegram(db: Session, user: dict, telegram_id: int) -> None:
    db.execute(update(User).where(User.id == user["id"]).values(telegram_user_id=telegram_id))
    db.commit()


def run(db: Session, day: date, **kwargs):
    return run_evening(db, day, LinearCarProvider(), walking(120)(), **kwargs)


def invitations(db: Session) -> list[Booking]:
    db.expire_all()
    return list(
        db.scalars(select(Booking).where(Booking.expires_at.is_not(None)).order_by(Booking.id))
    )


def test_schedules_create_one_ride_per_day_while_active(evening) -> None:
    client, db, day = evening
    _, driver = register_and_login(client, "schedule-driver@example.com")
    _, passenger = register_and_login(client, "schedule-passenger@example.com")
    weekday = day.isoweekday()
    trip_schedule = client.post(
        "/api/v1/trip-schedules",
        headers=driver,
        json={
            "vehicle_id": vehicle(client, driver, 3),
            "origin": START,
            "destination": END,
            "origin_name": "Дом",
            "destination_name": "Работа",
            "weekdays": [weekday],
            "local_time": "08:00",
            "offered_seats": 2,
        },
    )
    assert trip_schedule.status_code == 201, trip_schedule.text
    assert trip_schedule.json()["auto_invite"] is True
    assert datetime.fromisoformat(trip_schedule.json()["next_at"]) == at(day, 8)
    other_day = (weekday % 7) + 1
    ride_schedule = client.post(
        "/api/v1/ride-schedules",
        headers=passenger,
        json={
            "pickup": STOPS[0],
            "dropoff": DROPOFF,
            "weekdays": [weekday, other_day],
            "local_time": "08:05",
            "max_walk_minutes": 3,
        },
    )
    assert ride_schedule.status_code == 201, ride_schedule.text
    schedule_id = uuid.UUID(trip_schedule.json()["id"])

    now = datetime.now(UTC)
    assert create_rides(db, [day], now, LinearCarProvider()) == 2
    assert create_rides(db, [day], now, LinearCarProvider()) == 0  # one ride per date
    trips = client.get("/api/v1/trips/me", headers=driver).json()
    (trip,) = [t for t in trips if datetime.fromisoformat(t["departure_at"]) == at(day, 8)]
    assert (trip["schedule_id"], trip["offered_seats"], trip["origin_name"]) == (
        str(schedule_id),
        2,
        "Дом",
    )
    rides = client.get("/api/v1/passenger-requests/me", headers=passenger).json()
    assert [r["max_walk_minutes"] for r in rides if r["schedule_id"]] == [3]

    # Not on other weekdays, not while paused, not after the end date.
    next_day = day + timedelta(days=1)
    assert create_rides(db, [next_day], now, LinearCarProvider()) == 1  # the passenger's only
    paused = client.post(f"/api/v1/trip-schedules/{schedule_id}/pause", headers=driver)
    assert (paused.json()["status"], paused.json()["next_at"]) == ("paused", None)
    week_later = day + timedelta(days=7)
    assert create_rides(db, [week_later], now, LinearCarProvider(), ride_schedule_ids=[]) == 0
    resumed = client.post(f"/api/v1/trip-schedules/{schedule_id}/resume", headers=driver)
    assert resumed.json()["status"] == "active"
    db.execute(update(TripSchedule).where(TripSchedule.id == schedule_id).values(valid_until=day))
    db.commit()
    assert create_rides(db, [week_later], now, LinearCarProvider(), ride_schedule_ids=[]) == 0

    # Only the owner sees and changes a schedule; deleting it keeps its trips.
    _, stranger = register_and_login(client, "schedule-stranger@example.com")
    assert client.get("/api/v1/trip-schedules/me", headers=stranger).json() == []
    assert client.delete(f"/api/v1/trip-schedules/{schedule_id}", headers=stranger).status_code == (
        404
    )
    assert client.delete(f"/api/v1/trip-schedules/{schedule_id}", headers=driver).status_code == 204
    assert client.get("/api/v1/trip-schedules/me", headers=driver).json() == []
    kept = client.get(f"/api/v1/trips/{trip['id']}", headers=driver).json()
    assert (kept["status"], kept["schedule_id"]) == ("active", None)


def test_schedule_validation(evening) -> None:
    client, _, day = evening
    _, driver = register_and_login(client, "schedule-checks@example.com")
    base = {
        "vehicle_id": vehicle(client, driver, 2),
        "origin": START,
        "destination": END,
        "origin_name": "Дом",
        "destination_name": "Работа",
        "weekdays": [1, 2, 3, 4, 5],
        "local_time": "08:00",
        "offered_seats": 2,
    }
    past = (day - timedelta(days=5)).isoformat()
    response = client.post(
        "/api/v1/trip-schedules", headers=driver, json={**base, "valid_until": past}
    )
    assert (response.status_code, response.json()["detail"]) == (
        422,
        "Schedule end date must not be in the past",
    )
    response = client.post(
        "/api/v1/trip-schedules", headers=driver, json={**base, "offered_seats": 3}
    )
    assert (response.status_code, response.json()["detail"]) == (422, "Too many offered seats")
    assert client.post(
        "/api/v1/trip-schedules", headers=driver, json={**base, "weekdays": []}
    ).status_code == (422)


def test_evening_run_invites_each_passenger_once_across_trips(evening) -> None:
    client, db, day = evening
    drivers = [register_and_login(client, f"evening-driver-{i}@example.com") for i in range(2)]
    riders = [register_and_login(client, f"evening-rider-{i}@example.com") for i in range(3)]
    for offset, (user, _) in enumerate(drivers + riders):
        in_telegram(db, user, 900000101 + offset)
    # Driver 0 rides by schedule; driver 1 posted a one-off trip for that day.
    (_, first), (_, second) = drivers
    scheduled = client.post(
        "/api/v1/trip-schedules",
        headers=first,
        json={
            "vehicle_id": vehicle(client, first, 2),
            "origin": START,
            "destination": END,
            "origin_name": "Start",
            "destination_name": "End",
            "weekdays": [day.isoweekday()],
            "local_time": "08:00",
            "offered_seats": 2,
            "max_detour_minutes": 10,
        },
    )
    assert scheduled.status_code == 201, scheduled.text
    one_off = create_trip(
        client, second, seats=2, origin=START, destination=END, departure=at(day, 8, 10)
    )
    # Rider 0 rides by schedule, the others posted one-off requests.
    response = client.post(
        "/api/v1/ride-schedules",
        headers=riders[0][1],
        json={
            "pickup": STOPS[0],
            "dropoff": DROPOFF,
            "weekdays": [day.isoweekday()],
            "local_time": "08:05",
        },
    )
    assert response.status_code == 201, response.text
    for index in (1, 2):
        request(client, riders[index][1], STOPS[index], at(day, 8, 5))

    now = datetime.now(UTC)
    report = run(db, day, now=now)
    assert (report.ran, report.trips, report.invitations, report.deferred) == (True, 2, 3, 0)
    invited = invitations(db)
    trips = Counter(booking.trip_id for booking in invited)
    first_trip = db.scalar(
        select(Trip.id).where(Trip.schedule_id == uuid.UUID(scheduled.json()["id"]))
    )
    assert trips == Counter({first_trip: 2, uuid.UUID(one_off): 1})
    assert len({booking.passenger_request_id for booking in invited}) == 3
    expiry = now + timedelta(minutes=180)
    assert all(b.status == BookingStatus.PENDING and b.expires_at == expiry for b in invited)
    scheduled_request = db.scalar(
        select(PassengerRequest.id).where(PassengerRequest.schedule_id.is_not(None))
    )
    assert scheduled_request in {booking.passenger_request_id for booking in invited}

    # Done once: a repeated run does nothing, a forced one only handles new trips.
    assert run(db, day).ran is False
    forced = run(db, day, force=True)
    assert (forced.ran, forced.trips, forced.invitations) == (True, 2, 3)
    assert len(invitations(db)) == 3

    kinds = Counter(db.scalars(select(Notification.kind)))
    assert kinds == Counter(
        {NotificationKind.INVITATION_RECEIVED: 3, NotificationKind.EVENING_SUMMARY: 2}
    )
    sent: list[tuple[int, str, tuple]] = []

    class Recorder:
        def send(self, chat_id: int, text: str, buttons=()) -> Delivery:
            sent.append((chat_id, text, tuple(buttons)))
            return Delivery.SENT

    assert deliver_due(db, Recorder()) == 5
    deadline = f"{expiry.astimezone(BISHKEK):%H:%M}"
    summaries = [item for item in sent if item[0] in (900000101, 900000102)]
    assert len(summaries) == 2
    for chat, text, buttons in summaries:
        trip_id = first_trip if chat == 900000101 else one_off
        assert "Приглашения отправлены: Тестовый пользователь" in text
        assert f"Ждём ответа до {deadline}" in text
        assert buttons == (Button("Отменить поездку", f"cancel_trip={trip_id}"),)
        assert "74." not in text and "42." not in text
    invitation_texts = [text for chat, text, _ in sent if chat >= 900000103]
    assert len(invitation_texts) == 3
    assert all(f"Ответьте до {deadline}" in text for text in invitation_texts)


def test_evening_run_skips_busy_passengers_and_only_proposes_without_auto_invite(
    evening,
) -> None:
    client, db, day = evening
    (_, manual), (_, busy_driver) = (
        register_and_login(client, "manual-driver@example.com"),
        register_and_login(client, "north-driver@example.com"),
    )
    (_, free), (_, busy) = (
        register_and_login(client, "free-rider@example.com"),
        register_and_login(client, "busy-rider@example.com"),
    )
    response = client.post(
        "/api/v1/trips",
        headers=manual,
        json={
            "vehicle_id": vehicle(client, manual, 3),
            "origin": START,
            "destination": END,
            "origin_name": "Start",
            "destination_name": "End",
            "departure_at": at(day, 8).isoformat(),
            "offered_seats": 3,
            "auto_invite": False,
        },
    )
    assert response.status_code == 201, response.text
    manual_trip = response.json()["id"]
    north = create_trip(
        client,
        busy_driver,
        seats=1,
        origin=NORTH_START,
        destination=NORTH_END,
        departure=at(day, 8),
    )
    request(client, free, STOPS[0], at(day, 8, 5))
    request(client, busy, STOPS[1], at(day, 8, 5))
    # The busy rider already asked for a seat on another trip at that time.
    booked = client.post(
        "/api/v1/bookings",
        headers=busy,
        json={"trip_id": north, "pickup": NORTH_START, "dropoff": NORTH_END},
    )
    assert booked.status_code == 201, booked.text

    report = run(db, day)
    assert (report.trips, report.invitations) == (2, 0)
    db.expire_all()
    result = db.get(EveningResult, uuid.UUID(manual_trip))
    assert (result.auto_invite, result.proposed, result.invited) == (False, 1, 0)
    # The proposal itself is still the driver's to send, as before the evening.
    found = client.get(f"/api/v1/trips/{manual_trip}/passengers", headers=manual).json()
    assert len(found["items"]) == 2


def test_evening_invitation_holds_its_seat_until_it_expires(evening) -> None:
    client, db, day = evening
    _, driver = register_and_login(client, "hold-driver@example.com")
    _, invited = register_and_login(client, "hold-invited@example.com")
    _, other = register_and_login(client, "hold-other@example.com")
    trip = create_trip(client, driver, seats=1, origin=START, destination=END, departure=at(day, 8))
    request(client, invited, STOPS[0], at(day, 8, 5))
    now = datetime.now(UTC)
    assert run(db, day, now=now).invitations == 1
    (invitation,) = invitations(db)

    # While the invitation is open, its seat is not for anyone else.
    taken = client.post(
        "/api/v1/bookings",
        headers=other,
        json={"trip_id": trip, "pickup": STOPS[1], "dropoff": DROPOFF},
    )
    assert (taken.status_code, taken.json()["detail"]) == (
        409,
        "Not enough free seats on the trip",
    )
    search = client.post(
        "/api/v1/trips/search",
        headers=other,
        json={
            "pickup": STOPS[1],
            "dropoff": DROPOFF,
            "desired_departure_at": at(day, 8, 5).isoformat(),
        },
    )
    assert search.json()["items"] == []
    mine = client.get("/api/v1/bookings/me", headers=invited).json()
    assert mine[0]["expires_at"] is not None

    # Too late to accept once the time is up, even before the expiry job runs.
    db.execute(
        update(Booking).where(Booking.id == invitation.id).values(expires_at=now - timedelta(1))
    )
    db.commit()
    late = client.post(f"/api/v1/bookings/{invitation.id}/confirm", headers=invited)
    assert (late.status_code, late.json()["detail"]) == (409, "Invitation has expired")
    assert expire_invitations(db, now) == 1
    assert client.get("/api/v1/bookings/me", headers=invited).json()[0]["status"] == "expired"
    # The seat is free again.
    again = client.post(
        "/api/v1/bookings",
        headers=other,
        json={"trip_id": trip, "pickup": STOPS[1], "dropoff": DROPOFF},
    )
    assert again.status_code == 201, again.text


def test_accepted_evening_invitation_keeps_its_seat(evening) -> None:
    client, db, day = evening
    _, driver = register_and_login(client, "keep-driver@example.com")
    _, invited = register_and_login(client, "keep-invited@example.com")
    create_trip(client, driver, seats=1, origin=START, destination=END, departure=at(day, 8))
    request(client, invited, STOPS[0], at(day, 8, 5))
    run(db, day)
    (invitation,) = invitations(db)
    accepted = client.post(f"/api/v1/bookings/{invitation.id}/confirm", headers=invited)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "confirmed"
    assert expire_invitations(db, datetime.now(UTC) + timedelta(days=1)) == 0


def test_evening_run_waits_for_the_router_and_for_a_run_in_progress(evening) -> None:
    client, db, day = evening
    _, driver = register_and_login(client, "wait-driver@example.com")
    create_trip(client, driver, seats=1, origin=START, destination=END, departure=at(day, 8))
    now = datetime.now(UTC)
    report = run_evening(db, day, None, None, now=now)
    assert (report.ran, report.trips, report.deferred) == (True, 0, 1)
    db.expire_all()
    assert db.get(EveningRun, day).finished_at is None
    # Another process is on it: leave it alone until it is stale.
    assert run(db, day, now=now + timedelta(minutes=5)).ran is False
    retried = run(db, day, now=now + timedelta(minutes=16))
    assert (retried.ran, retried.trips, retried.deferred) == (True, 1, 0)
    db.expire_all()
    assert db.get(EveningRun, day).finished_at is not None
