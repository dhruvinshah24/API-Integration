"""Smoke tests for Milestone 1.1 configuration and FastAPI app factory."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.main import create_app


def test_env_example_parses_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    """The repository .env.example template must parse cleanly into Settings."""
    env_example = Path(__file__).resolve().parents[3] / ".env.example"
    assert env_example.is_file()

    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("CORS_ORIGINS", raising=False)
    settings = Settings(_env_file=env_example)
    assert settings.cors_origins == ["http://localhost:5173"]
    assert settings.app_env == "development"


def test_cors_origins_accepts_csv_and_json() -> None:
    """CORS_ORIGINS accepts both comma-separated and JSON array formats."""
    csv_settings = Settings(
        _env_file=None,
        cors_origins="http://localhost:5173, http://127.0.0.1:5173",
    )
    json_settings = Settings(
        _env_file=None,
        cors_origins='["http://localhost:5173"]',
    )
    assert csv_settings.cors_origins == ["http://localhost:5173", "http://127.0.0.1:5173"]
    assert json_settings.cors_origins == ["http://localhost:5173"]


def test_settings_defaults_load_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    """Default development settings load without requiring a local .env file."""
    monkeypatch.delenv("APP_ENV", raising=False)
    settings = Settings(_env_file=None)

    assert settings.app_name == "Integration Automation Platform"
    assert settings.app_env == "development"
    assert settings.ai_provider == "mock"
    assert settings.api_port == 8000


def test_settings_reject_default_secret_in_production(monkeypatch: pytest.MonkeyPatch) -> None:
    """Production environment must reject the development placeholder JWT secret."""
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        Settings(_env_file=None, app_env="production")


def test_settings_reject_debug_in_production() -> None:
    """Production environment must reject debug=True."""
    with pytest.raises(ValidationError, match="DEBUG"):
        Settings(
            _env_file=None,
            app_env="production",
            jwt_secret_key="a" * 40,
            debug=True,
        )


def test_get_settings_is_cached() -> None:
    """get_settings returns a cached Settings instance."""
    get_settings.cache_clear()
    first = get_settings()
    second = get_settings()
    assert first is second


def test_create_app_uses_settings() -> None:
    """FastAPI app factory applies title and version from Settings."""
    settings = Settings(_env_file=None, app_name="Test IAP", app_version="0.1.0-test")
    app = create_app(settings)

    assert app.title == "Test IAP"
    assert app.version == "0.1.0-test"
