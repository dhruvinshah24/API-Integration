"""Domain exceptions and FastAPI HTTP exception handlers."""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)


class DomainError(Exception):
    """Base exception for application domain failures."""

    status_code: int = status.HTTP_400_BAD_REQUEST
    error_code: str = "domain_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NotFoundError(DomainError):
    """Raised when a requested resource does not exist in scope."""

    status_code = status.HTTP_404_NOT_FOUND
    error_code = "not_found"


class ConflictError(DomainError):
    """Raised on conflicting state or unique resource violations."""

    status_code = status.HTTP_409_CONFLICT
    error_code = "conflict"


class UnauthorizedError(DomainError):
    """Raised when caller credentials or identity headers are missing/invalid."""

    status_code = status.HTTP_401_UNAUTHORIZED
    error_code = "unauthorized"


class ForbiddenError(DomainError):
    """Raised when caller lacks permission for the requested action."""

    status_code = status.HTTP_403_FORBIDDEN
    error_code = "forbidden"


class ValidationDomainError(DomainError):
    """Raised when business validation fails."""

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    error_code = "validation_error"


def register_exception_handlers(app: FastAPI) -> None:
    """Attach domain and fallback error handlers to FastAPI."""

    @app.exception_handler(DomainError)
    async def handle_domain_error(_request: Request, exc: DomainError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.message, "error_code": exc.error_code},
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled application error: %s", type(exc).__name__)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Internal server error.", "error_code": "internal_error"},
        )
