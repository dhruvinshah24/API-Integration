"""Password hashing (Argon2id) and JWT token issuance/verification."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.config import Settings
from app.core.errors import UnauthorizedError

_PASSWORD_HASHER = PasswordHasher()
# Pre-computed Argon2id hash used to equalize timing when a login email does not exist.
_DUMMY_HASH = _PASSWORD_HASHER.hash("dummy-timing-equalizer-secret")


@dataclass(frozen=True, slots=True)
class TokenPayload:
    """Decoded and validated JWT access token claims."""

    user_id: uuid.UUID
    email: str
    jti: str
    expires_at: datetime


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _PASSWORD_HASHER.hash(plain_password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plaintext password against a stored Argon2id hash."""
    try:
        return bool(_PASSWORD_HASHER.verify(hashed_password, plain_password))
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def dummy_verify_password(plain_password: str) -> None:
    """Run Argon2 verification against a dummy hash to mitigate timing enumeration."""
    verify_password(plain_password, _DUMMY_HASH)


def create_access_token(
    *,
    user_id: uuid.UUID,
    email: str,
    settings: Settings,
    expires_delta: timedelta | None = None,
) -> tuple[str, int]:
    """Create a signed JWT access token and return (token, expires_in_seconds)."""
    now = datetime.now(UTC)
    ttl = (
        expires_delta
        if expires_delta is not None
        else timedelta(minutes=settings.jwt_expire_minutes)
    )
    expires_at = now + ttl
    payload = {
        "sub": str(user_id),
        "email": email,
        "type": "access",
        "jti": str(uuid.uuid4()),
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    encoded = jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)
    return encoded, max(1, int(ttl.total_seconds()))


def decode_access_token(token: str, settings: Settings) -> TokenPayload:
    """Decode and validate a JWT access token, raising UnauthorizedError on failure."""
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["sub", "email", "type", "jti", "exp", "iat"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise UnauthorizedError("Access token has expired.") from exc
    except jwt.InvalidTokenError as exc:
        raise UnauthorizedError("Invalid access token.") from exc

    if claims.get("type") != "access":
        raise UnauthorizedError("Invalid token type.")

    try:
        user_id = uuid.UUID(str(claims["sub"]))
        email = str(claims["email"])
        jti = str(claims["jti"])
        expires_at = datetime.fromtimestamp(int(claims["exp"]), tz=UTC)
    except (KeyError, TypeError, ValueError) as exc:
        raise UnauthorizedError("Malformed token claims.") from exc

    return TokenPayload(user_id=user_id, email=email, jti=jti, expires_at=expires_at)
