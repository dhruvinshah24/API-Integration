"""Pydantic request and response schemas for Integration Cases."""

from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _validate_repo_source_path(value: str | None) -> str | None:
    """Validate optional repo_source_path against path traversal and absolute paths."""
    if value is None:
        return None
    cleaned = value.strip().replace("\\", "/")
    if not cleaned:
        return None
    if "\x00" in cleaned or cleaned.startswith("/") or (len(cleaned) >= 2 and cleaned[1] == ":"):
        raise ValueError("repo_source_path must be a relative path inside samples/.")
    parts = PurePosixPath(cleaned).parts
    if ".." in parts:
        raise ValueError("repo_source_path must not contain '..' path traversal segments.")
    if parts[0] != "samples":
        raise ValueError("repo_source_path must stay within the 'samples/' directory.")
    return cleaned


class IntegrationCaseCreate(BaseModel):
    """Payload for creating a new Integration Case."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=3, max_length=255)
    goal: str = Field(min_length=5, max_length=5000)
    constraints_json: dict[str, Any] = Field(default_factory=dict)
    repo_source_path: str | None = Field(default=None, max_length=500)

    @field_validator("title", "goal")
    @classmethod
    def strip_non_empty(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Field must not be blank.")
        return stripped

    @field_validator("repo_source_path")
    @classmethod
    def validate_repo_path(cls, value: str | None) -> str | None:
        return _validate_repo_source_path(value)


class IntegrationCaseUpdate(BaseModel):
    """Payload for PATCH updates to permitted Integration Case fields only.

    System-controlled fields (status, current_stage, workspace_id, created_by,
    active_doc_hash, active_commit_sha, active_plan_version) are forbidden.
    """

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=3, max_length=255)
    goal: str | None = Field(default=None, min_length=5, max_length=5000)
    constraints_json: dict[str, Any] | None = None
    repo_source_path: str | None = Field(default=None, max_length=500)

    @field_validator("title", "goal")
    @classmethod
    def strip_optional_non_empty(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("Field must not be blank.")
        return stripped

    @field_validator("repo_source_path")
    @classmethod
    def validate_repo_path(cls, value: str | None) -> str | None:
        return _validate_repo_source_path(value)


class IntegrationCaseResponse(BaseModel):
    """Serialized Integration Case response."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    created_by: uuid.UUID
    title: str
    goal: str
    constraints_json: dict[str, Any]
    status: str
    current_stage: int
    repo_source_path: str | None
    active_doc_hash: str | None
    active_commit_sha: str | None
    active_plan_version: int | None
    design_summary: dict[str, str] | None = None
    created_at: datetime
    updated_at: datetime


class IntegrationCaseListResponse(BaseModel):
    """Paginated list of Integration Cases."""

    items: list[IntegrationCaseResponse]
    total: int
    limit: int
    offset: int
