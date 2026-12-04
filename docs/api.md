# API

Базовый префикс: `/api/v1`. Интерактивная OpenAPI-документация доступна на `/docs`.

## Реализовано

- `GET /api/v1/health/live` → `200 {"status":"ok"}`.
- `GET /api/v1/health/ready` → `200` со статусом БД и версией PostGIS либо `503` с понятной ошибкой.
- `GET /api/v1/health/routing` → реальный тестовый маршрут OSRM, `200` или `503`.
- `POST /api/v1/auth/register` → регистрация по JSON с `name`, `email`, `password`; `201` либо `409` для повторного email.
- `POST /api/v1/auth/login` → JSON с `email`, `password`; возвращает Bearer JWT на 30 минут.
- `POST /api/v1/auth/telegram` → JSON с `init_data` — строкой подписанных данных запуска Telegram Mini App как есть (`Telegram.WebApp.initData`, в адресе страницы — `#tgWebAppData`). Возвращает тот же Bearer JWT; при первом входе создаёт пользователя по Telegram-id. Неверная подпись, устаревшая `auth_date` или повтор полей — `401`; сервер без `TELEGRAM_BOT_TOKEN` — `503`.
- `GET /api/v1/auth/me` → текущий пользователь (Bearer); у пользователя, пришедшего из Telegram, `email: null`.
- `GET /api/v1/hubs` → активные хабы (вузы) и открытый спрос у них на ближайшие сутки (Bearer); см. раздел «Хабы и время прибытия».
- `POST /api/v1/vehicles`, `GET /api/v1/vehicles`, `GET/PUT /api/v1/vehicles/{id}` → свои автомобили.
- `POST /api/v1/trips`, `GET /api/v1/trips/me`, `GET /api/v1/trips/{id}`, `POST /api/v1/trips/{id}/cancel` → свои поездки.
- `POST /api/v1/trips/search` → предварительный/дорожный подбор активных поездок других водителей (Bearer).
- `POST /api/v1/passenger-requests`, `GET /api/v1/passenger-requests/me`, `POST /api/v1/passenger-requests/{id}/cancel` → публикация, просмотр и отмена своих запросов А→Б.
- `GET /api/v1/trips/{id}/passengers` → подбор запросов пассажиров для собственной активной поездки; чужая поездка даёт `404`.
- `POST /api/v1/trips/{id}/invitations` → приглашение пассажира по его запросу в собственную поездку; решение за пассажиром.
- `POST /api/v1/trip-schedules`, `GET /api/v1/trip-schedules/me`, `POST /api/v1/trip-schedules/{id}/pause`, `POST /api/v1/trip-schedules/{id}/resume`, `DELETE /api/v1/trip-schedules/{id}` → регулярные поездки водителя; `/api/v1/ride-schedules` с теми же действиями — регулярные поездки пассажира. См. «Регулярные поездки и вечерний подбор».
- `POST /api/v1/routing/route` → одиночный дорожный маршрут А→Б для карты (Bearer).
- `POST /api/v1/routing/preview` → сравнение двух дорожных маршрутов для карты (Bearer).
- `POST /api/v1/bookings` → заявка пассажира; `GET /api/v1/bookings/me` → свои заявки и полученные приглашения.
- `GET /api/v1/bookings/incoming` → заявки и отправленные приглашения на поездки водителя (необязательный `trip_id`); `GET /api/v1/bookings/{id}` → карточка для пассажира или водителя.
- `POST /api/v1/bookings/{id}/confirm` и `/reject` → решение второго участника (водителя по заявке пассажира, пассажира по приглашению); `/cancel` → отмена пассажиром или водителем.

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
  "requested_seats": 1,
  "max_walk_minutes": 5
}
```

`max_walk_minutes` — сколько пассажир готов пройти пешком до посадки на маршруте водителя и от высадки: `0`, `3` или `5` (по умолчанию `5`; другое значение — `422`). Ответ содержит `items` с карточкой `trip`, `pickup_distance_m`, `dropoff_distance_m`, `departure_difference_minutes`, а также `limit` и `offset`. Расстояния до точек — геодезические метры PostGIS, **не** длина дороги. `requested_seats` по умолчанию 1 (диапазон 1–8). Показываются только поездки, где свободных мест (предложенные минус подтверждённые) не меньше `requested_seats`; ожидающие заявки и приглашения места не резервируют.

Без настроенного дорожного сервиса ответ имеет `quality: "preliminary"`, `routing_checked: false`. При настроенном OSRM каждый элемент содержит собственные `quality` (`preliminary` либо `road_checked`), `routing_checked`, а проверенные элементы — `detour_minutes`, `detour_distance_m`, `pickup_eta_at`, `pickup_time_difference_minutes`, `driver_route`, `shared_route`, а также `selected_pickup` — где водитель заберёт пассажира — и `pickup_walking_minutes` — сколько идти до этой точки (`0` — посадка в точке А). Если пешком выгоднее, чем заезд к двери, `selected_pickup` — виртуальная остановка на маршруте водителя ([ADR 0009](decisions/0009-virtual-stops.md)); `pickup_eta_at` — когда туда подъедет машина. Бронировать нужно с `pickup` = `selected_pickup`. Каждый `RoadRoute` содержит `distance_m`, `duration_seconds` и GeoJSON LineString `geometry` с координатами `[longitude, latitude]`. Верхний `quality` бывает `road_checked`, `mixed` или `preliminary`; верхний `routing_checked` истинен, только если все кандидаты текущей страницы были успешно проверены. Неподходящие по дороге кандидаты удаляются **после** `limit`/`offset`, поэтому страница может быть короткой. Параметры и ограничения — в [matching.md](matching.md).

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

Ответ содержит `id`, `trip_id`, `passenger_id`, точки, число мест, `status`, `created_at`, `updated_at`, а также `route_quality`, `detour_minutes`, `detour_distance_m`, `routing_checked_at`. Без OSRM или при его отказе заявка остаётся `preliminary`, дорожные метрики равны `null`; при успешной проверке — `road_checked` с метриками. Дорожный маршрут с объездом выше лимита даёт `422`. Переходы: `pending → confirmed|rejected|cancelled`, `confirmed → cancelled`. Подтверждает или отклоняет участник, который бронь не создавал: водитель — заявку пассажира (`initiated_by: "passenger"`), пассажир — приглашение водителя (`initiated_by: "driver"`); попытка создателя даёт `404`. Отменить активную бронь могут оба участника. После отмены поездки все её ожидающие и подтверждённые заявки становятся `cancelled`. Дублирующая активная заявка, повторный переход статуса или нехватка свободных мест дают `409`; чужая заявка — `404`. На поездку можно подтвердить несколько броней, пока сумма их `requested_seats` не превышает `offered_seats`. Ответ брони также содержит `initiated_by` и `passenger_request_id` (заполнен у приглашений), `passenger_name` и сводку поездки `trip`: `origin_name`, `destination_name`, `departure_at`, `status`, `driver_name`, `vehicle_make_model`, `vehicle_color` — чтобы участники узнали друг друга и машину. Email и точные точки начала/конца поездки в бронь не входят. Контакт появляется только у **подтверждённой** брони: `trip.driver_telegram_username` и `passenger_telegram_username` — username участников в Telegram, если он у них есть; у остальных статусов оба поля `null`.

Уведомления: если у получателя есть Telegram-аккаунт и на сервере задан `TELEGRAM_BOT_TOKEN`, бот сообщает ему о новой заявке и новом приглашении, о подтверждении и отказе, об отмене брони другим участником и об отмене поездки. Отдельного API у уведомлений нет: событие записывается в той же транзакции, что и изменение брони, а отправляется фоновым потоком ([ADR 0007](decisions/0007-telegram-mini-app.md)). Сообщение получает только второй участник; если автор отзывает ещё не решённую заявку или приглашение, не уведомляется никто.

`POST /api/v1/bookings/{id}/confirm`: если в поездке уже есть подтверждённые пассажиры и маршрутизатор настроен, маршрут через всех них и подтверждаемого пассажира проверяется заново (объезд, +`MATCHING_MAX_EXTRA_DISTANCE_M`, окно ETA посадки для броней по заявкам, места на каждом участке). Не помещается — `409`; маршрутизатор недоступен — `503`; набор подтверждённых пассажиров изменился во время проверки — `409`, повторите запрос. Без настроенного маршрутизатора проверяются только места. Подтверждение приглашения отменяет другие ожидающие приглашения той же заявки: заявка может быть подтверждена только в одной поездке. Отмена заявки пассажира (`/passenger-requests/{id}/cancel`) отменяет её активные брони и приглашения.

Пример `POST /api/v1/trips/{id}/invitations` от имени водителя поездки:

```json
{
  "passenger_request_id": "UUID_ЗАЯВКИ_ИЗ_ПОДБОРА",
  "pickup": {"longitude": 74.5949, "latitude": 42.8754},
  "dropoff": {"longitude": 74.61, "latitude": 42.862}
}
```

`pickup` и `dropoff` необязательны: это точки посадки и высадки на маршруте водителя из группового подбора (`selected_pickup`, `selected_dropoff`); без них используются точки заявки. Ответ `201` — бронь `pending` с `initiated_by: "driver"`. Нужен настроенный автомобильный маршрутизатор, а для точки в стороне от точек заявки — ещё и пешеходный (иначе `503`). Пеший путь от точки А заявки до `pickup` и от `dropoff` до точки Б не может быть длиннее лимита заявки `max_walk_minutes` (не больше `MATCHING_WALKING_LIMIT_SECONDS`), иначе `422`. Сдвинуть конец у хаба нельзя — `422` `A stop at a hub cannot be moved`. Маршрут через всех подтверждённых пассажиров и приглашённого должен укладываться в те же лимиты, иначе `422`. Заявка уже подтверждена в другой поездке, неактивна или у пассажира уже есть активная бронь на эту поездку — `409`; собственная заявка — `422`; чужая поездка — `404`. Объезд приглашения (`detour_minutes`, `detour_distance_m`) относится ко всему маршруту с подтверждёнными пассажирами на момент проверки.

## Хабы и время прибытия

Хаб — общая точка многих поездок, сейчас пять вузов Бишкека ([ADR 0008](decisions/0008-hubs.md)). `GET /api/v1/hubs` возвращает список с полями `id`, `code`, `name`, `short_name`, `kind` (`university` или `business_center`), `location` и двумя списками интервалов `arrivals` (к хабу, по сроку прибытия) и `departures` (из хаба, по времени посадки или выезда). Интервал — `{"at": начало получаса, "passengers": места в неподобранных активных запросах, "free_seats": свободные места в активных поездках}`; не больше шести интервалов на направление, горизонт — 24 часа. Пустые интервалы не возвращаются.

Каждый конец поездки (`origin`/`destination`) и запроса пассажира (`pickup`/`dropoff`) задаётся **либо** точкой, **либо** `*_hub_id`. Для хаба точку и название подставляет backend; `origin_name`/`destination_name` нужны только для точек. Ответы поездки, запроса и брони возвращают обе формы: точку и `*_hub_id` (или `null`).

Время зависит от того, куда едут:

- **к хабу** — `arrive_by`, к какому времени быть у хаба (поездка водителя и запрос или поиск пассажира);
- **иначе** — `departure_at` у поездки и `desired_departure_at` у пассажира, как раньше.

Пример поездки к хабу. `departure_at` в запросе не передаётся: backend вычисляет его как `arrive_by` минус дорожное время до хаба минус `max_detour_minutes` и возвращает в ответе.

```json
{
  "vehicle_id": "UUID_ВАШЕГО_АВТОМОБИЛЯ",
  "origin": {"longitude": 74.569, "latitude": 42.8775},
  "origin_name": "Джал",
  "destination_hub_id": "UUID_ХАБА_ИЗ_GET_HUBS",
  "arrive_by": "2026-12-04T08:50:00+06:00",
  "offered_seats": 3,
  "max_detour_minutes": 15
}
```

Пример поиска (и запроса пассажира) к хабу:

```json
{
  "pickup": {"longitude": 74.582, "latitude": 42.872},
  "dropoff_hub_id": "UUID_ХАБА_ИЗ_GET_HUBS",
  "arrive_by": "2026-12-04T09:00:00+06:00",
  "requested_seats": 1
}
```

Такой поиск возвращает только поездки к тому же хабу, прибывающие в окне `[arrive_by − MATCHING_ARRIVAL_WINDOW_MINUTES, arrive_by]`; у элементов заполнено `arrival_difference_minutes` (на сколько раньше срока), а `departure_difference_minutes` и `pickup_time_difference_minutes` равны `null`. Запрос пассажира со сроком в ответе имеет `desired_departure_at: null`. Сводка поездки в брони содержит `trip.arrive_by`.

Ошибки: `422` — неизвестный или деактивированный хаб (`Hub not found`), у конца нет ни точки, ни хаба или есть оба, время не той формы (`Trips to a hub need arrive_by, other trips need departure_at`, `Rides to a hub need arrive_by, other rides need desired_departure_at`), прибытие так скоро, что выезжать уже поздно (`Arrival is too soon for this route`), срок прибытия в прошлом (`Arrival time must be in the future`), нет проезда до хаба (`No road route between origin and destination`), приглашение пассажира со сроком в поездку к другому хабу или прибывающую позже срока (`Trip does not arrive at the passenger's hub in time`). Без дорожного маршрутизатора поездку к хабу создать нельзя — `503`.

## Регулярные поездки и вечерний подбор

Решение — [ADR 0010](decisions/0010-schedules-and-evening-matching.md). Расписание — одно направление по дням недели. Каждый его день становится обычной поездкой или запросом пассажира: их создаёт вечерний подбор накануне в 20:00 по Бишкеку, а если этот подбор уже прошёл — сразу при создании или возобновлении расписания.

Пример регулярной поездки водителя к хабу (тела `POST /trip-schedules`); концы и места — как у `POST /trips`:

```json
{
  "vehicle_id": "UUID_ВАШЕГО_АВТОМОБИЛЯ",
  "origin": {"longitude": 74.569, "latitude": 42.8775},
  "origin_name": "Джал",
  "destination_hub_id": "UUID_ХАБА_ИЗ_GET_HUBS",
  "weekdays": [1, 2, 3, 4, 5],
  "local_time": "08:50",
  "valid_until": "2027-05-31",
  "offered_seats": 3,
  "max_detour_minutes": 15,
  "auto_invite": true
}
```

- `weekdays` — дни недели ISO (1 — понедельник … 7 — воскресенье), от одного до семи; повторы убираются, порядок сортируется.
- `local_time` — время на часах Бишкека **без** смещения (`"08:50"`; секунды отбрасываются): выезд, а при `destination_hub_id` — срок прибытия, из которого для каждого дня считается выезд (ADR 0008). Время со смещением — `422`.
- `valid_until` — необязательный последний день; дата в прошлом — `422` `Schedule end date must not be in the past`.
- `auto_invite` (по умолчанию `true`) — вечером приглашать подходящих пассажиров от имени водителя. Есть и у `POST /trips`: разовые поездки на завтра тоже участвуют в вечернем подборе.

`POST /ride-schedules` принимает концы пассажира (`pickup`/`pickup_hub_id`, `dropoff`/`dropoff_hub_id`), `weekdays`, `local_time` (посадка, а к хабу — срок прибытия), `valid_until`, `requested_seats` и `max_walk_minutes` (`0`/`3`/`5`).

Ответы содержат поля запроса, точки, `status` (`active` или `paused`), `created_at` и `next_at` — ближайший момент поездки по расписанию (`null` на паузе или если дней больше нет). Пауза и возобновление возвращают расписание; удаление — `204`. Уже созданные поездки и запросы при паузе и удалении остаются (у удалённого расписания их `schedule_id` становится `null`). Чужое или удалённое расписание — `404` `Schedule not found`. Для регулярной поездки к хабу нужен дорожный маршрутизатор (`503`, как и для разовой).

Ответы поездки и запроса пассажира содержат `schedule_id` (или `null`), поездки — ещё `auto_invite`.

**Вечерний подбор.** В 20:00 для каждой активной поездки завтрашнего дня по очереди выезда backend строит тот же групповой план, что `GET /trips/{id}/passengers`, но только на свободные места и только из запросов без брони и приглашения, чьи пассажиры не едут другой поездкой в пределах ±2 часов. При `auto_invite` найденные пассажиры получают приглашение от имени водителя — бронь `pending` с `initiated_by: "driver"` и `expires_at` (подбор + 3 часа, то есть 23:00, но не позже выезда). До `expires_at` приглашение держит места: поиск, подбор, бронирование и подтверждение считают его как подтверждённое. Не принятое вовремя приглашение получает статус `expired`; попытка принять его после срока — `409` `Invitation has expired`. Водитель получает в бот сводку с кнопкой отмены поездки.

## Клиент

Интерфейс карты доступен на `http://localhost:5173`. OpenAPI остаётся исполняемым источником точного контракта.

Режимы водитель/пассажир — переключатель интерфейса, не постоянная роль аккаунта. `POST /passenger-requests` принимает те же поля, что и поиск: `pickup` или `pickup_hub_id`, `dropoff` или `dropoff_hub_id`, `desired_departure_at` или (к хабу) `arrive_by` с часовым смещением, `requested_seats` (1–8) и `max_walk_minutes` (`0`/`3`/`5`, по умолчанию `5`); ответ возвращает `max_walk_minutes`. `GET /trips/{id}/passengers` возвращает `quality`, `items`, `limit`, `offset`; каждый элемент содержит `request`, расстояния до дорожной линии в метрах, качество проверки и, при `road_checked`, объезд, ETA посадки, исходный и совместный GeoJSON-маршруты. Отмена исключает запрос из поиска. Публикация запроса не создаёт `booking`: бронь появляется, когда пассажир бронирует найденную поездку или водитель приглашает его по запросу.

Текущий ответ `GET /trips/{id}/passengers` дополнительно содержит `baseline_route`, `final_route`, GeoJSON-полигоны `corridor_500` и `corridor_1000`, `assigned_count`, `rejected`, `max_extra_distance_m` и `reason` (`router_unavailable`, `walking_router_unavailable`, `no_route` при предварительном результате). В `items` — **назначенные в предложенном групповом плане**, а не все географические кандидаты; у каждого `selected_pickup` и `pickup_walking_minutes` (посадка и путь до неё), `selected_dropoff` и `walking_minutes` (высадка и путь от неё), `corridor_m` и ETA посадки — подъезда машины к `selected_pickup`. `detour_distance_m`/`detour_minutes` каждого элемента относятся к **общему итоговому маршруту**, а не к отдельному пассажиру. При `preliminary` подтверждённые `items` пусты. Пагинация ограничивает исходных кандидатов до планирования, глобального оптимума не обещает. Подробности — [matching.md](matching.md).

Подбор начинается с пассажиров, уже держащих места в поездке (подтверждённых и с действующим вечерним приглашением): их остановки входят в `final_route`, их число — в `confirmed_count`, в `items` они не повторяются, а новые кандидаты ограничены свободными местами. Заявки, уже подтверждённые в какой-либо поездке, не предлагаются. Поле `booking` элемента — активная бронь или приглашение этого пассажира на эту поездку (`id`, `status`, `initiated_by`) либо `null`. `reason: "confirmed_route_infeasible"` означает, что в лимиты не помещаются сами подтверждённые пассажиры (например, после обновления дорожного графа); тогда `quality: "preliminary"` и `items` пусты.

