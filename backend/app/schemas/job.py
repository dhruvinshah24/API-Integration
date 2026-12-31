"""Pydantic schemas for Jobs and Audit Events."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class JobType(StrEnum):
    """Supported job types in the platform."""

    DUMMY_NOOP = "dummy_noop"
    ANALYSE_DOCS = "analyse_docs"
    ANALYSE_REPO = "analyse_repo"
    ANALYSE_GAPS = "analyse_gaps"
    GENERATE_PLAN = "generate_plan"


class JobStatus(StrEnum):
    """Database-backed job lifecycle states."""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class JobCreateRequest(BaseModel):
    """Request payload for creating an asynchronous background job."""

    model_config = ConfigDict(extra="forbid")

    job_type: JobType = JobType.DUMMY_NOOP
    payload_json: dict[str, Any] = Field(default_factory=dict)
    max_attempts: int = Field(default=3, ge=1, le=5)


class JobResponse(BaseModel):
    """Serialized Job record."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    case_id: uuid.UUID
    created_by: uuid.UUID
    job_type: str
    status: JobStatus
    progress_pct: int
    current_step: str | None
    payload_json: dict[str, Any]
    result_json: dict[str, Any] | None
    error_json: dict[str, Any] | None
    attempts: int
    max_attempts: int
    lease_owner: str | None
    lease_expires_at: datetime | None
    heartbeat_at: datetime | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class JobListResponse(BaseModel):
    """Paginated list of Jobs."""

    items: list[JobResponse]
    total: int
    limit: int
    offset: int


class AuditEventResponse(BaseModel):
    """Serialized immutable AuditEvent record."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    case_id: uuid.UUID | None
    actor_id: uuid.UUID | None
    actor_type: str
    event_type: str
    resource_type: str
    resource_id: str | None
    details_json: dict[str, Any]
    correlation_id: str | None
    created_at: datetime


class AuditEventListResponse(BaseModel):
    """Paginated list of AuditEvents."""

    items: list[AuditEventResponse]
    total: int
    limit: int
    offset: int
