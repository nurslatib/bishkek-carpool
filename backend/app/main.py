from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.router import api_router
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.services.evening import EveningScheduler
from app.services.notifications import NotificationWorker, TelegramBotApi


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    token = settings.telegram_bot_token.get_secret_value()
    # Without a bot token there is no one to send notifications through (ADR 0007).
    worker = None
    if token:
        sender = TelegramBotApi(
            token,
            settings.telegram_api_base_url,
            settings.telegram_timeout_seconds,
            settings.telegram_mini_app_url,
        )
        worker = NotificationWorker(SessionLocal, sender, settings.notification_poll_seconds)
        worker.start()
    # Evening run and invitation expiry (ADR 0010); off unless SCHEDULER_ENABLED.
    scheduler = None
    if settings.scheduler_enabled:
        scheduler = EveningScheduler(SessionLocal, settings.scheduler_poll_seconds)
        scheduler.start()
    try:
        yield
    finally:
        if scheduler is not None:
            scheduler.stop()
        if worker is not None:
            worker.stop()


def create_app() -> FastAPI:
    settings = get_settings()
    application = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=lifespan,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.include_router(api_router, prefix=settings.api_v1_prefix)
    return application


app = create_app()
