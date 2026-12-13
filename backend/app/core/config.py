import re
from datetime import time
from functools import lru_cache
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "Bishkek Carpool API"
    app_env: str = "local"
    api_v1_prefix: str = "/api/v1"
    database_url: str = "postgresql+psycopg://carpool:carpool_local_only@localhost:5432/carpool"
    cors_origins: str = "http://localhost:5173"
    log_level: str = "INFO"
    jwt_secret: SecretStr = SecretStr("local-only-change-this-before-deployment-32")
    access_token_minutes: int = 30
    matching_time_window_minutes: int = Field(default=60, ge=1, le=1440)
    matching_pickup_radius_m: int = Field(default=2000, ge=1, le=50000)
    matching_dropoff_radius_m: int = Field(default=2000, ge=1, le=50000)
    matching_max_direction_deviation_degrees: int = Field(default=60, ge=0, le=180)
    matching_max_extra_distance_m: int = Field(default=2000, ge=0, le=20000)
    matching_walking_limit_seconds: int = Field(default=600, ge=0, le=3600)
    # A ride to a hub may arrive at most this much before the passenger's deadline.
    matching_arrival_window_minutes: int = Field(default=30, ge=0, le=180)
    routing_base_url: str = ""
    walking_routing_base_url: str = ""
    routing_timeout_seconds: float = Field(default=1.5, gt=0, le=10)
    routing_max_checks_per_search: int = Field(default=5, ge=1, le=100)
    routing_max_snap_distance_m: int = Field(default=100, ge=1, le=2000)
    # Locations per OSRM /table request: osrm-routed's --max-table-size, 100 by default.
    routing_table_max_coordinates: int = Field(default=100, ge=4, le=10000)
    # Telegram Mini App login and bot notifications (ADR 0007); empty token disables both.
    telegram_bot_token: SecretStr = SecretStr("")
    telegram_init_data_max_age_seconds: int = Field(default=86400, ge=60, le=604800)
    telegram_api_base_url: str = "https://api.telegram.org"
    telegram_mini_app_url: str = ""
    telegram_timeout_seconds: float = Field(default=5, gt=0, le=30)
    notification_poll_seconds: float = Field(default=5, ge=1, le=300)
    # Schedules and the evening batch matching (ADR 0010). The scheduler thread runs
    # the evening run and expires invitations; it is off unless enabled, e.g. in tests.
    scheduler_enabled: bool = False
    scheduler_poll_seconds: float = Field(default=30, ge=1, le=600)
    # Local Asia/Bishkek time of the evening run for the next day.
    evening_match_time: time = time(20, 0)
    # How long an evening invitation holds its seats waiting for the passenger.
    evening_invitation_minutes: int = Field(default=180, ge=15, le=720)

    @model_validator(mode="after")
    def validate_auth_settings(self) -> "Settings":
        secret = self.jwt_secret.get_secret_value()
        if len(secret) < 32:
            raise ValueError("JWT_SECRET must contain at least 32 characters")
        if self.app_env != "local" and secret == "local-only-change-this-before-deployment-32":
            raise ValueError("Set a unique JWT_SECRET outside local development")
        if not 1 <= self.access_token_minutes <= 1440:
            raise ValueError("ACCESS_TOKEN_MINUTES must be between 1 and 1440")
        for configured_url in (self.routing_base_url, self.walking_routing_base_url):
            if not configured_url:
                continue
            url = urlsplit(configured_url)
            if (
                url.scheme not in ("http", "https")
                or not url.hostname
                or url.username
                or url.password
                or url.query
                or url.fragment
            ):
                raise ValueError("Routing URLs must be HTTP(S) base URLs without credentials")
        token = self.telegram_bot_token.get_secret_value()
        if token and not re.fullmatch(r"\d+:[A-Za-z0-9_-]{20,}", token):
            raise ValueError("TELEGRAM_BOT_TOKEN must look like '<bot id>:<secret>'")
        api = urlsplit(self.telegram_api_base_url)
        if api.scheme not in ("http", "https") or not api.hostname or api.username or api.query:
            raise ValueError("TELEGRAM_API_BASE_URL must be an HTTP(S) base URL")
        if self.app_env != "local" and api.scheme != "https":
            raise ValueError("TELEGRAM_API_BASE_URL must use HTTPS outside local development")
        if self.telegram_mini_app_url and urlsplit(self.telegram_mini_app_url).scheme != "https":
            raise ValueError("TELEGRAM_MINI_APP_URL must be an HTTPS link")
        if self.evening_match_time.tzinfo is not None:
            raise ValueError("EVENING_MATCH_TIME is a local Asia/Bishkek time without an offset")
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
