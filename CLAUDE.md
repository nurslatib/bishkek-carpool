# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

@AGENTS.md

Выше импортирован `AGENTS.md`: обязательные проверки и правила изменений. Здесь — порядок работы, команды и то, что в архитектуре видно только по нескольким файлам. Документация и общение — на русском.

## Порядок работы: каждый шаг под контролем пользователя

1. **План до кода.** Задача начинается с плана в чате: цель (какую проблему продукта решает), затрагиваемые слои и файлы, изменения схемы БД (миграция), изменения контракта API, нужен ли ADR, риски, как будет проверено. Код — после согласия. Спрашивать только о продуктовых решениях; технические выбирать самому и называть в плане.
2. **Границы задачи.** Найденное вне задачи (баг, долг, расхождение документации) не исправлять молча: упомянуть в отчёте и исправлять отдельно с согласия. Исключение — то, что ломает текущую задачу.
3. **Ветки и коммиты.** Одна задача — одна ветка `feat/<тема>`; если она строится поверх другой несмёрженной ветки, сказать об этом в плане. Коммит, push, remote, PR — только по просьбе пользователя. Сообщение коммита: заголовок, пустая строка, пункты изменений, ссылки на ADR и миграцию.
4. **Отчёт в конце задачи** — всегда в одном формате:
   - **Что изменено** — по слоям: БД/миграции, backend, контракт API, frontend, документация.
   - **Проверки** — команды и фактический результат (число прошедших/пропущенных тестов, сборка, health).
   - **Не проверено** — и почему (например, нет бота, нет графа OSRM).
   - **Оставлено в окружении** — должно быть «ничего»: тестовые данные удалены, фоновые процессы остановлены, контейнеры в обычной конфигурации.
   - **Следующий шаг / вопросы.**
5. **Журнал изменений.** Каждая задача добавляет запись сверху раздела «Не выпущено» в `CHANGELOG.md` — в том же коммите, что и изменение: дата, задача, ветка и разделы по формату из шапки журнала. Писать о том, что изменилось для пользователя и контракта (API, БД, настройки), а не пересказывать коммит. Обязательно указывать «Не проверено», если что-то не проверено.
6. **Ручные проверки без следов.** Тестовые пользователи — `e2e-*@example.com` и `telegram_user_id >= 900000000`; удалять в порядке `notifications` (по пользователям, броням и поездкам) `→ evening_results → bookings → passenger_requests → trips → ride_schedules, trip_schedules → vehicles → users`; строку `evening_runs` ручного прогона подбора — тоже, иначе настоящий подбор на эту дату не запустится. Остановка фоновой задачи `npm run dev` не убивает дочерний `node` — освобождать порт 5173 отдельно. Временные env backend-контейнера (фейковый токен бота и т. п.) — вернуть через `docker compose up -d --no-build --force-recreate backend`.
7. **ADR не переписывать.** Изменившееся решение — новый ADR; в старом — пометка «Обновление <дата>: …» со ссылкой.

## Команды

Backend (из `backend/`, Python 3.13, venv `.venv`):

```bash
ruff check . && ruff format --check .
pytest                                   # без БД: unit-тесты, интеграционные пропускаются
pytest tests/test_telegram.py::test_name # один тест; -k "фрагмент" — по имени
```

Интеграционные тесты — только на PostGIS и только на БД с суффиксом `_test` (иначе conftest падает намеренно). Без `DATABASE_URL` и Alembic, и приложение работают с **основной** БД `carpool` — для экспериментов с миграциями всегда задавайте тестовую:

```bash
docker compose up -d db
docker compose exec db createdb -U carpool carpool_test   # один раз
export DATABASE_URL=postgresql+psycopg://carpool:carpool_local_only@127.0.0.1:5432/carpool_test RUN_DB_TESTS=1
alembic upgrade head && alembic check   # check: модели и миграции не расходятся
alembic downgrade -1 && alembic upgrade head   # проверка отката новой миграции
pytest
RUN_OSRM_TESTS=1 pytest tests/test_stage5_integration.py::test_live_osrm_driver_matches_passenger_request  # нужен живой OSRM на :5000
```

`pyproject.toml` уже добавляет `-q`; лишний `-q` прячет итоговую строку pytest. Миграции: файл `YYYYMMDD_NNNN_<описание>.py`, `revision = "YYYYMMDD_NNNN"`, `down_revision` — предыдущая.

Frontend (из `frontend/`): `npm run build` — единственная проверка (tsc + сборка Vite, она же в CI). `npm run lint` сейчас не работает: нет `eslint.config.js`. `npm run dev` — dev-сервер на 5173.

Стенд: подготовка графов OSRM — `scripts/prepare-osrm.ps1` и `scripts/prepare-osrm-foot.ps1` (один раз, данные в игнорируемом `data/`), затем `docker compose up -d`. Если `docker compose up --build` падает на bake/`--allow=fs.read`, соберите образ отдельно (`docker build -t bishkek-carpool-backend backend`) и запустите с `--no-build`. Health: `/api/v1/health/live`, `/ready`, `/routing`, `/walking` на `:8000`. В Git Bash на Windows значения вида `/api/v1` в env превращаются в пути — используйте `MSYS_NO_PATHCONV=1` или PowerShell. Контейнер `frontend` монтирует `./frontend`, но на Windows Vite в нём может не увидеть правок — `docker compose restart frontend`. Вечерний подбор вручную — `docker compose exec backend python -m app.evening_match --date ГГГГ-ММ-ДД [--force]`. Маршруты поездок после обновления графа OSRM — `docker compose exec backend python -m app.trip_routes --all`.

## Архитектура

**Слои.** `api/v1/routes` (транспорт, `get_current_user`) → `services` (сценарии, транзакции, блокировки) → `models`. Каталог `app/repositories/` пуст: запросы живут в сервисах. Сервисы сами бросают `HTTPException` с английским `detail` — **эти строки являются контрактом с frontend**: `frontend/src/api/client.ts` переводит их на русский по точному совпадению. Новую или изменённую строку `detail` добавляйте в словарь `messages` там же.

**Подбор — два встречных направления.**
- Пассажир ищет поездки: `services/matching.py::search_trips` — PostGIS-фильтр: окно времени и коридор 1000 м вокруг хранимого маршрута поездки `trips.route` (у поездки без маршрута — по-старому, по концам); затем одна car- и одна foot-матрица `/table` на страницу (`_estimates`) отсекают заведомо неподходящих, а не более `ROUTING_MAX_CHECKS_PER_SEARCH` дорожных проверок (`routing.assess_route`) достаются лучшим оценкам.
- Водитель ищет пассажиров: `services/passenger_requests.py::find_passengers` — кандидаты вдоль геометрии дороги водителя (коридоры 500/1000 м), варианты пешей высадки по foot-OSRM, затем `group_planning.plan_group` — жадная ограниченная вставка, где уже подтверждённые пассажиры `fixed`. Ходьба волны — одна foot-матрица (`virtual_stops.walk_times`); вставки оцениваются по car-матрице (`_Legs`, `_estimate`) и проверяются `/route` лениво, лучшие первыми.
- Виртуальные остановки (ADR 0009): посадка и высадка — точка пассажира или ближайшая точка маршрута водителя (`services/virtual_stops.py`), пешком не дольше `max_walk_minutes` запроса или поиска. Выбор и порядок вставки — по `group_planning.stop_cost` = 2 × объезд + ходьба; при равенстве — пешком. Поиск выбирает посадку в `matching._PickupChooser`. Концы у хаба не переносятся.
- Хабы (ADR 0008): конец поездки или запроса — точка или `*_hub_id`; сервис подставляет точку хаба, поэтому геопоиск не знает о хабах. Знает о них только время: к хабу — `arrive_by`, и у поездки `departure_at` выводится из него в `services/trips.py::_departure_for` (дорога + `max_detour_minutes`), поэтому лимит объезда гарантирует прибытие к сроку. Каталог — `app/data/hubs.json`, синхронизация `python -m app.sync_hubs` (в Compose — при старте), спрос — `services/hubs.py::list_hubs`.
- `services/trip_plan.py` — общий подсчёт мест и маршрута через подтверждённых пассажиров; им пользуются бронирование, групповой подбор и поиск, чтобы считать одинаково.
- Маршрутизатор — `RoutingProvider` (`services/routing.py`): пустой `ROUTING_BASE_URL` → провайдера нет → результат `preliminary`. Прямая линия никогда не выдаётся за дорогу. В тестах — fake-провайдеры (`LinearCarProvider`, `NoFootProvider` из `tests/test_stage5_integration.py`).
- Маршрут поездки и матрицы (ADR 0011): `trips.route` — маршрут водителя А → Б без попутчиков, **индекс, а не истина**: лимиты всегда проверяет свежий `/route`. Заполняется в `trips.create_trip`, дозаполняется `trips.fill_routes` (тик планировщика, `python -m app.trip_routes [--all]`). Матрица `/table` — нижняя граница только по **времени** (OSRM не разворачивается в промежуточной точке), по расстоянию — нет: по ней отсекают лишь объезд и опоздание с запасом `BOUND_SLACK_SECONDS`, а лишний путь проверяет `/route`. Матрица необязательна: `routing.has_table(provider)`; провайдер без `table` (fake в тестах) идёт по старому пути.

**Брони.** Одна таблица `bookings` для заявок пассажиров и приглашений водителя (`initiated_by`); решает участник, который бронь не создавал. Инварианты продублированы в БД: триггер `bookings_trip_capacity`, частичные уникальные индексы, CHECK. Порядок блокировок: поездка → заявка пассажира → брони. Место держат подтверждённые брони и действующие вечерние приглашения (`pending` с `expires_at` в будущем) — все проверки мест считают их через `trip_plan.holds_seats`/`held_rides`; триггер в БД видит только подтверждённые. Подтверждение считает маршрут через всех, кто держит место, до блокировки и под блокировкой проверяет, что их набор не изменился (иначе `409`, повторить). Подробно — ADR 0006, 0010 и `docs/data-model.md`.

**Уведомления и Telegram (ADR 0007).** Любой переход статуса брони, о котором должен узнать второй участник, вызывает `services/notifications.py::notify()` в той же транзакции — это outbox-таблица `notifications` без текста. Фоновый поток `NotificationWorker` запускается в `main.lifespan` только при `TELEGRAM_BOT_TOKEN` и отправляет через Bot API; текст собирает `render()` в момент отправки. Вход Mini App — `services/telegram_auth.py` (проверка подписи initData); у такого пользователя нет email и пароля. Клиент не подключает `telegram-web-app.js` — намеренно, см. `frontend/src/telegram/webApp.ts`. Уведомление относится к брони или, как вечерняя сводка, к поездке (`notify_trip`, CHECK `notification_one_subject`); кнопки бота — `web_app` с параметром для клиента (`?cancel_trip=<id>`).

**Расписания и вечерний подбор (ADR 0010).** Расписание (`trip_schedules`, `ride_schedules`) само ни с кем не подбирается: `services/schedules.py::create_rides` превращает его день в обычную поездку или запрос с `schedule_id` и `schedule_date` (пара уникальна, повтор безопасен). Время расписания — `TIME` по часам Бишкека; даты считайте через `schedules.local_date`/`local_moment`, не через UTC. `services/evening.py::EveningScheduler` — поток в процессе API (только при `SCHEDULER_ENABLED`; в коде выключен, в Compose включён): раз в `SCHEDULER_POLL_SECONDS` истекает просроченные приглашения, а после 20:00 Asia/Bishkek запускает `run_evening` на завтра — тот же `plan_passengers(evening=True)`, что и кнопка водителя, по поездке на транзакцию под её блокировкой, с отметкой в `evening_results`; прогон занимается строкой `evening_runs`.

**Frontend.** Без роутера и стейт-менеджера: `App.tsx` → `hooks/useSession.ts` (JWT в `sessionStorage`, автовход в Telegram) → `pages/PassengerPanel.tsx` / `DriverPanel.tsx`. URL API собираются только в `api/carpool.ts`; типы ответов — `types/api.ts` (источник истины — OpenAPI `/docs`). «Мои поездки» обновляются опросом раз в 30 с (`usePolling`). GeoJSON `[lon, lat]` ↔ Leaflet `[lat, lon]`. `VITE_API_URL=/api/v1` направляет запросы через прокси Vite (`vite.config.ts`) — так один HTTPS-туннель обслуживает Mini App.

**Тесты.** Фикстура `db_client` (`tests/conftest.py`) выполняет весь тест в откатываемой транзакции с подменой `get_db`. Основные API-сценарии и общие помощники (`register_and_login`, `create_trip`, fake-провайдеры) — в `tests/test_stage5_integration.py`; другие файлы тестов импортируют их оттуда.

## Где что описано

`docs/api.md` — контракт и коды ошибок; `docs/matching.md` — параметры подбора `MATCHING_*`/`ROUTING_*`; `docs/data-model.md` — таблицы и инварианты; `docs/security.md` — приватность и секреты; `docs/testing.md` — тесты и ручные сценарии; `docs/development.md` — локальный запуск Telegram Mini App; `docs/decisions/` — ADR 0001–0011; `docs/roadmap.md` — статус этапов; `CHANGELOG.md` — что изменилось по задачам.
