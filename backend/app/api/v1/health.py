"""Health check API endpoint."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.schemas.health import HealthResponse

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
def health_check(
    response: Response,
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> HealthResponse:
    """Verify API responsiveness and live PostgreSQL connectivity."""
    try:
        db.execute(text("SELECT 1"))
        return HealthResponse(
            status="ok",
            database="ok",
            app_env=settings.app_env,
            version=settings.app_version,
        )
    except SQLAlchemyError as exc:
        logger.warning("Database health check failed: %s", type(exc).__name__)
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return HealthResponse(
            status="degraded",
            database="unavailable",
            app_env=settings.app_env,
            version=settings.app_version,
        )
