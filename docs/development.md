# Разработка

Основной путь запуска — `docker compose up --build`. Backend отдельно запускается командами из README. Настройки читаются из `backend/.env`, если процесс стартует из `backend/`; Compose передаёт их напрямую.

Обычный цикл: новая ветка → небольшое изменение → новая миграция при изменении схемы → Ruff → pytest → обновление документации → review. Никогда не правьте уже применённую миграцию ради нового изменения. Alembic исключает из сравнения `spatial_ref_sys`: этой таблицей владеет расширение PostGIS.

Remote подключается вручную командами из README. CI рассчитан на GitHub Actions, но не требует создания GitHub-репозитория. Он проверяет backend (Ruff, Alembic на PostGIS, pytest) и frontend (`npm ci`, затем `npm run build`: проверка типов `tsc` и production-сборка Vite). Перед изменением зависимостей frontend обновляйте `package-lock.json` через `npm install`: `npm ci` в CI и Dockerfile откажется работать с рассинхронизированным lock-файлом. `.gitattributes` фиксирует LF-переводы строк, потому что контейнеры и CI работают в Linux.

