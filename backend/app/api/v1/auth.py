"""Authentication API endpoints (/auth/login, /auth/me)."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.config import Settings, get_settings
from app.db.models.auth import User
from app.db.session import get_db
from app.schemas.auth import (
    CurrentUserResponse,
    LoginRequest,
    TokenResponse,
    UserSummary,
)
from app.services.auth.service import AuthService

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=TokenResponse)
def login(
    payload: LoginRequest,
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> TokenResponse:
    """Authenticate using email and password and return a Bearer JWT."""
    service = AuthService(db)
    user, access_token, expires_in = service.authenticate_user(
        email=payload.email,
        password=payload.password,
        settings=settings,
    )
    logger.info(
        "User authenticated",
        extra={"extra_fields": {"user_id": str(user.id), "email": user.email}},
    )
    return TokenResponse(
        access_token=access_token,
        expires_in=expires_in,
        user=UserSummary.model_validate(user),
    )


@router.get("/me", response_model=CurrentUserResponse)
def get_me(
    current_user: User = Depends(get_current_user),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> CurrentUserResponse:
    """Return the authenticated user's profile and workspace memberships."""
    workspaces = AuthService(db).list_user_workspaces(current_user.id)
    return CurrentUserResponse(
        user=UserSummary.model_validate(current_user),
        workspaces=workspaces,
    )
