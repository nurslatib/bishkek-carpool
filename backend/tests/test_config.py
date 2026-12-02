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
