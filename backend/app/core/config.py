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
    routing_base_url: str = ""
    walking_routing_base_url: str = ""
    routing_timeout_seconds: float = Field(default=1.5, gt=0, le=10)
    routing_max_checks_per_search: int = Field(default=5, ge=1, le=100)
    routing_max_snap_distance_m: int = Field(default=100, ge=1, le=2000)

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
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
