"""Pydantic request and response schemas for authentication and workspaces."""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class LoginRequest(BaseModel):
    """Email/password authentication request."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=256)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        normalized = value.strip().lower()
        if "@" not in normalized or " " in normalized:
            raise ValueError("Invalid email format.")
        return normalized


class UserSummary(BaseModel):
    """Public user profile (never exposes hashed_password)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    full_name: str
    is_active: bool


class WorkspaceMembershipSummary(BaseModel):
    """Workspace membership entry with role."""

    workspace_id: uuid.UUID
    workspace_name: str
    workspace_slug: str
    role: Literal["admin", "developer", "viewer"]


class TokenResponse(BaseModel):
    """Bearer JWT response returned by /api/v1/auth/login."""

    access_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105
    expires_in: int
    user: UserSummary


class CurrentUserResponse(BaseModel):
    """Authenticated user profile and workspace memberships."""

    user: UserSummary
    workspaces: list[WorkspaceMembershipSummary]
