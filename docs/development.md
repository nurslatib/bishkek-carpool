# Разработка

Основной путь запуска — `docker compose up --build`. Backend отдельно запускается командами из README. Настройки читаются из `backend/.env`, если процесс стартует из `backend/`; Compose передаёт их напрямую.

Обычный цикл: новая ветка → небольшое изменение → новая миграция при изменении схемы → Ruff → pytest → обновление документации → review. Никогда не правьте уже применённую миграцию ради нового изменения. Alembic исключает из сравнения `spatial_ref_sys`: этой таблицей владеет расширение PostGIS.

Remote подключается вручную командами из README. CI рассчитан на GitHub Actions, но не требует создания GitHub-репозитория. Он проверяет backend (Ruff, Alembic на PostGIS, pytest) и frontend (`npm ci`, затем `npm run build`: проверка типов `tsc` и production-сборка Vite). Перед изменением зависимостей frontend обновляйте `package-lock.json` через `npm install`: `npm ci` в CI и Dockerfile откажется работать с рассинхронизированным lock-файлом. `.gitattributes` фиксирует LF-переводы строк, потому что контейнеры и CI работают в Linux.

## Вечерний подбор локально

В Compose планировщик включён (`SCHEDULER_ENABLED=true`): в 20:00 по Бишкеку он подбирает попутчиков на завтра ([ADR 0010](decisions/0010-schedules-and-evening-matching.md)). Чтобы не ждать вечера, запустите подбор вручную в контейнере: `docker compose exec backend python -m app.evening_match --date <ГГГГ-ММ-ДД>` (без `--date` — на завтра); повторить уже завершённый прогон — `--force`. Время проще сдвинуть настройкой `EVENING_MATCH_TIME` в корневом `.env` и `docker compose up -d backend`. Процесс backend вне Compose планировщик не запускает, пока не задано `SCHEDULER_ENABLED=true`.

## Telegram Mini App локально

Без бота всё работает как раньше: вход по email, уведомлений нет, `POST /auth/telegram` отвечает `503`. Решение и риски — [ADR 0007](decisions/0007-telegram-mini-app.md).

1. **Бот.** В Telegram откройте [@BotFather](https://t.me/BotFather) → `/newbot` → имя и username, оканчивающийся на `bot`. BotFather пришлёт токен вида `123456789:AA…`. Это секрет: только в корневой `.env` (он в `.gitignore`), не в чаты, задачи и скриншоты. Утёкший токен меняется командой `/revoke`.
2. **HTTPS.** Telegram открывает Mini App только по HTTPS. Локально подойдёт туннель к dev-серверу Vite, например `cloudflared tunnel --url http://localhost:5173` — он выдаст адрес `https://<случайное-имя>.trycloudflare.com`. Через тот же адрес клиент ходит и в API: Vite проксирует `/api` на backend, поэтому второй туннель и CORS не нужны.
3. **Настройки** в корневом `.env`:

   ```dotenv
   TELEGRAM_BOT_TOKEN=<токен от BotFather>
   TELEGRAM_MINI_APP_URL=https://<имя>.trycloudflare.com
   VITE_API_URL=/api/v1
   VITE_ALLOWED_HOSTS=.trycloudflare.com
   ```

   `TELEGRAM_MINI_APP_URL` необязателен: с ним в сообщениях бота появляется кнопка «Открыть приложение». После изменения выполните `docker compose up -d` — Compose пересоздаст backend и frontend с новыми переменными.
4. **Кнопка в боте.** В @BotFather: `/mybots` → ваш бот → *Bot Settings* → *Menu Button* → адрес туннеля (или *Configure Mini App* — тогда приложение откроется и по ссылке `t.me/<бот>/<имя>`). Адрес quick-туннеля меняется при каждом запуске `cloudflared`; обновляйте его в BotFather и в `.env`.
5. **Проверка.** Откройте бота и нажмите «Start» — без этого бот не сможет написать вам первым, и уведомления получат статус `failed`. Нажмите кнопку меню: клиент войдёт под вашим профилем Telegram без пароля. Для сценария нужны два аккаунта Telegram (водитель и пассажир); второй может быть на другом устройстве или в Telegram Web.

При отдельном запуске Vite в Git Bash на Windows задайте `MSYS_NO_PATHCONV=1`, иначе `VITE_API_URL=/api/v1` превратится в путь `C:/Program Files/Git/api/v1`. В PowerShell: `$env:VITE_API_URL='/api/v1'; npm run dev`.
