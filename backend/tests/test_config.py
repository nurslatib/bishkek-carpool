import pytest
from pydantic import ValidationError
from pytest import MonkeyPatch

from app.core.config import Settings


def test_cors_origins_are_read_from_csv_environment(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv(
        "CORS_ORIGINS",
        "http://localhost:5173, http://127.0.0.1:5173",
    )

    settings = Settings()

    assert settings.cors_origin_list == [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]


def test_matching_thresholds_are_configurable_and_bounded(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv("MATCHING_PICKUP_RADIUS_M", "750")
    assert Settings().matching_pickup_radius_m == 750

    monkeypatch.setenv("MATCHING_PICKUP_RADIUS_M", "0")
    with pytest.raises(ValidationError):
        Settings()


def test_routing_url_requires_explicit_valid_configuration(monkeypatch: MonkeyPatch) -> None:
    assert Settings().routing_base_url == ""
    monkeypatch.setenv("ROUTING_BASE_URL", "https://routing.example.com")
    assert Settings().routing_base_url == "https://routing.example.com"
    monkeypatch.setenv("ROUTING_BASE_URL", "https://user:password@routing.example.com")
    with pytest.raises(ValidationError):
        Settings()


def test_telegram_settings_are_validated(monkeypatch: MonkeyPatch) -> None:
    assert Settings().telegram_bot_token.get_secret_value() == ""
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456789:" + "A" * 35)
    assert Settings().telegram_bot_token.get_secret_value().startswith("123456789:")
    # The token must not be echoed back in errors or reprs.
    assert "AAAA" not in repr(Settings())
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "not-a-token")
    with pytest.raises(ValidationError):
        Settings()
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN")

    monkeypatch.setenv("TELEGRAM_MINI_APP_URL", "http://t.me/example_bot/app")
    with pytest.raises(ValidationError):
        Settings()
    monkeypatch.setenv("TELEGRAM_MINI_APP_URL", "https://t.me/example_bot/app")
    assert Settings().telegram_mini_app_url == "https://t.me/example_bot/app"

    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("JWT_SECRET", "x" * 40)
    monkeypatch.setenv("TELEGRAM_API_BASE_URL", "http://telegram.internal")
    with pytest.raises(ValidationError):
        Settings()
