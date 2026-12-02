# API

Базовый префикс: `/api/v1`. Интерактивная OpenAPI-документация доступна на `/docs`.

## Реализовано

- `GET /api/v1/health/live` → `200 {"status":"ok"}`.
- `GET /api/v1/health/ready` → `200` со статусом БД и версией PostGIS либо `503` с понятной ошибкой.
- `GET /api/v1/health/routing` → реальный тестовый маршрут OSRM, `200` или `503`.
- `POST /api/v1/auth/register` → регистрация по JSON с `name`, `email`, `password`; `201` либо `409` для повторного email.
- `POST /api/v1/auth/login` → JSON с `email`, `password`; возвращает Bearer JWT на 30 минут.
- `GET /api/v1/auth/me` → текущий пользователь (Bearer).
- `POST /api/v1/vehicles`, `GET /api/v1/vehicles`, `GET/PUT /api/v1/vehicles/{id}` → свои автомобили.
- `POST /api/v1/trips`, `GET /api/v1/trips/me`, `GET /api/v1/trips/{id}`, `POST /api/v1/trips/{id}/cancel` → свои поездки.
- `POST /api/v1/trips/search` → предварительный/дорожный подбор активных поездок других водителей (Bearer).
- `POST /api/v1/passenger-requests`, `GET /api/v1/passenger-requests/me`, `POST /api/v1/passenger-requests/{id}/cancel` → публикация, просмотр и отмена своих запросов А→Б.
- `GET /api/v1/trips/{id}/passengers` → подбор запросов пассажиров для собственной активной поездки; чужая поездка даёт `404`.
- `POST /api/v1/routing/route` → одиночный дорожный маршрут А→Б для карты (Bearer).
- `POST /api/v1/routing/preview` → сравнение двух дорожных маршрутов для карты (Bearer).
- `POST /api/v1/bookings` → заявка пассажира; `GET /api/v1/bookings/me` → свои заявки.
- `GET /api/v1/bookings/incoming` → заявки на поездки водителя (необязательный `trip_id`); `GET /api/v1/bookings/{id}` → карточка для пассажира или водителя.
- `POST /api/v1/bookings/{id}/confirm` и `/reject` → решение водителя; `/cancel` → отмена пассажиром или водителем.

Пример создания поездки (все поля JSON, координаты строго longitude/latitude):

```json
{
  "vehicle_id": "UUID_ВАШЕГО_АВТОМОБИЛЯ",
  "origin": {"longitude": 74.5966, "latitude": 42.8746},
  "destination": {"longitude": 74.6212, "latitude": 42.8463},
  "origin_name": "Центр",
  "destination_name": "Университет",
  "departure_at": "2026-10-20T08:00:00+06:00",
  "offered_seats": 2,
  "max_detour_minutes": 15
}
```

Ошибка доступа к чужому автомобилю или поездке возвращает `404`, отсутствие/недействительность токена — `401`, неверные данные — `422`, конфликт статуса или вместимости — `409`. Списки принимают `limit` (1–100) и `offset` (от 0). `GET /trips/{id}` доступен только водителю; поисковая выдача содержит карточки подходящих поездок без контактов и данных входа.

Пример поиска (время должно быть будущим и содержать смещение UTC; координаты — longitude/latitude):

```json
{
  "pickup": {"longitude": 74.5966, "latitude": 42.8746},
  "dropoff": {"longitude": 74.6212, "latitude": 42.8463},
  "desired_departure_at": "2026-10-20T08:00:00+06:00",
  "requested_seats": 1
}
```

Ответ содержит `items` с карточкой `trip`, `pickup_distance_m`, `dropoff_distance_m`, `departure_difference_minutes`, а также `limit` и `offset`. Расстояния до точек — геодезические метры PostGIS, **не** длина дороги. `requested_seats` по умолчанию 1 (диапазон 1–8). Поездка с подтверждённой заявкой не показывается; ожидающие заявки не резервируют места.

Без настроенного дорожного сервиса ответ имеет `quality: "preliminary"`, `routing_checked: false`. При настроенном OSRM каждый элемент содержит собственные `quality` (`preliminary` либо `road_checked`), `routing_checked`, а проверенные элементы — `detour_minutes`, `detour_distance_m`, `pickup_eta_at`, `pickup_time_difference_minutes`, `driver_route` и `shared_route`. Каждый `RoadRoute` содержит `distance_m`, `duration_seconds` и GeoJSON LineString `geometry` с координатами `[longitude, latitude]`. Верхний `quality` бывает `road_checked`, `mixed` или `preliminary`; верхний `routing_checked` истинен, только если все кандидаты текущей страницы были успешно проверены. Неподходящие по дороге кандидаты удаляются **после** `limit`/`offset`, поэтому страница может быть короткой. Параметры и ограничения — в [matching.md](matching.md).

Пример `POST /api/v1/routing/preview` (Bearer) для карты:

```json
{
  "origin": {"longitude": 74.569, "latitude": 42.8775},
  "destination": {"longitude": 74.625, "latitude": 42.857},
  "pickup": {"longitude": 74.582, "latitude": 42.872},
  "dropoff": {"longitude": 74.61, "latitude": 42.862},
  "max_detour_minutes": 15
}
```

При успехе: `quality: "road_checked"`, `compatible`, две геометрии, длительности и объезд. При ошибке OSRM: `quality: "preliminary"`, `reason: "router_unavailable"`, геометрии `null`; при отсутствии проезда: `reason: "no_route"`.

Пример `POST /api/v1/bookings` от имени пассажира после поиска:

```json
{
  "trip_id": "UUID_НАЙДЕННОЙ_ПОЕЗДКИ",
  "pickup": {"longitude": 74.5966, "latitude": 42.8746},
  "dropoff": {"longitude": 74.6212, "latitude": 42.8463},
  "requested_seats": 1
}
```

Ответ содержит `id`, `trip_id`, `passenger_id`, точки, число мест, `status`, `created_at`, `updated_at`, а также `route_quality`, `detour_minutes`, `detour_distance_m`, `routing_checked_at`. Без OSRM или при его отказе заявка остаётся `preliminary`, дорожные метрики равны `null`; при успешной проверке — `road_checked` с метриками. Дорожный маршрут с объездом выше лимита даёт `422`. Переходы: `pending → confirmed|rejected|cancelled`, `confirmed → cancelled`. Только водитель подтверждает или отклоняет; отменить активную заявку могут оба участника. После отмены поездки все её ожидающие и подтверждённые заявки становятся `cancelled`. Дублирующая активная заявка, повторный переход статуса или отсутствие мест дают `409`; чужая заявка — `404`. Пока на одну поездку может быть подтверждена только одна заявка, даже если предложено больше мест.

Интерфейс карты доступен на `http://localhost:5173`. OpenAPI остаётся исполняемым источником точного контракта.

Режимы водитель/пассажир — переключатель интерфейса, не постоянная роль аккаунта. `POST /passenger-requests` принимает `pickup`, `dropoff`, `desired_departure_at` с часовым смещением и `requested_seats` (1–8). `GET /trips/{id}/passengers` возвращает `quality`, `items`, `limit`, `offset`; каждый элемент содержит `request`, расстояния до дорожной линии в метрах, качество проверки и, при `road_checked`, объезд, ETA посадки, исходный и совместный GeoJSON-маршруты. Отмена исключает запрос из поиска. Публикация запроса не создаёт `booking`; бронирование остаётся отдельным пассажирским действием.

Текущий ответ `GET /trips/{id}/passengers` дополнительно содержит `baseline_route`, `final_route`, GeoJSON-полигоны `corridor_500` и `corridor_1000`, `assigned_count`, `rejected`, `max_extra_distance_m` и `reason` (`router_unavailable`, `walking_router_unavailable`, `no_route` при предварительном результате). В `items` — **назначенные в предложенном групповом плане**, а не все географические кандидаты; у каждого `selected_dropoff`, `walking_minutes`, `corridor_m` и ETA посадки. `detour_distance_m`/`detour_minutes` каждого элемента относятся к **общему итоговому маршруту**, а не к отдельному пассажиру. При `preliminary` подтверждённые `items` пусты. Пагинация ограничивает исходных кандидатов до планирования, глобального оптимума не обещает. Подробности — [matching.md](matching.md).

