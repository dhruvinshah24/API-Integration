"""Health check response schema."""

from typing import Literal

from pydantic import BaseModel


class HealthResponse(BaseModel):
    """Health check payload reporting API and PostgreSQL status."""

    status: Literal["ok", "degraded"]
    database: Literal["ok", "unavailable"]
    app_env: str
    version: str
