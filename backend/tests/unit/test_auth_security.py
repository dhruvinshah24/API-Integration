"""Unit tests for Argon2id password hashing, JWT tokens, and dev-only seed guard."""

from __future__ import annotations

import uuid
from datetime import timedelta
from unittest.mock import MagicMock

import pytest

from app.core.config import Settings
from app.core.errors import UnauthorizedError
from app.core.security import (
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from app.db.seed import seed_dev_data


def test_password_hashing_and_verification() -> None:
    """Argon2id hashes verify matching passwords and reject mismatches/corrupt hashes."""
    hashed = hash_password("StrongPass!2026")
    assert hashed.startswith("$argon2")
    assert verify_password("StrongPass!2026", hashed) is True
    assert verify_password("WrongPass!2026", hashed) is False
    assert verify_password("StrongPass!2026", "not-a-valid-hash") is False


def test_jwt_create_and_decode_roundtrip() -> None:
    """Valid JWT decodes back to matching user_id and email."""
    settings = Settings(_env_file=None, app_env="test", jwt_secret_key="s" * 32)
    user_id = uuid.uuid4()
    token, expires_in = create_access_token(
        user_id=user_id,
        email="dev@local.dev",
        settings=settings,
    )
    assert expires_in == settings.jwt_expire_minutes * 60

    decoded = decode_access_token(token, settings)
    assert decoded.user_id == user_id
    assert decoded.email == "dev@local.dev"


def test_jwt_rejects_expired_and_tampered_tokens() -> None:
    """Expired tokens and tokens signed with a different key raise UnauthorizedError."""
    settings = Settings(_env_file=None, app_env="test", jwt_secret_key="k" * 32)
    other_settings = Settings(_env_file=None, app_env="test", jwt_secret_key="z" * 32)
    user_id = uuid.uuid4()

    expired_token, _ = create_access_token(
        user_id=user_id,
        email="dev@local.dev",
        settings=settings,
        expires_delta=timedelta(seconds=-5),
    )
    with pytest.raises(UnauthorizedError, match="expired"):
        decode_access_token(expired_token, settings)

    valid_token, _ = create_access_token(
        user_id=user_id,
        email="dev@local.dev",
        settings=settings,
    )
    with pytest.raises(UnauthorizedError, match="Invalid"):
        decode_access_token(valid_token, other_settings)


def test_seed_dev_data_refuses_non_development_environments() -> None:
    """Dev seed script must fail loudly outside APP_ENV=development."""
    mock_session = MagicMock()
    for env_name in ("test", "staging", "production"):
        kwargs: dict[str, object] = {"_env_file": None, "app_env": env_name}
        if env_name in {"staging", "production"}:
            kwargs["jwt_secret_key"] = "p" * 40
            kwargs["debug"] = False
        settings = Settings(**kwargs)  # type: ignore[arg-type]
        with pytest.raises(RuntimeError, match="Refusing to run dev seed"):
            seed_dev_data(mock_session, settings)
    mock_session.commit.assert_not_called()
