"""Execution authorization request and safe metadata responses."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.execution_validation import ExecutionValidationResult

ExecutionStatus = Literal["initializing", "initialized", "failed", "accepted", "rejected", "closed"]


class ExecutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_version: int = Field(ge=1, strict=True)
    expected_approval_digest: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class ExecutionPreflightResponse(BaseModel):
    ready: bool
    error_code: str | None = None
    detail: str | None = None


class ExecutionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workspace_id: UUID
    case_id: UUID
    plan_id: UUID
    plan_version: int
    approval_id: UUID
    approval_digest: str
    repository_source_id: UUID
    snapshot_hash: str
    execution_binding_digest: str
    authorized_by: UUID
    authorized_role: str
    status: ExecutionStatus
    failure_code: str | None
    retention_until: datetime | None
    cleaned_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ExecutionStepProgress(BaseModel):
    step_id: str
    commit: str
    files: list[str]
    validation: ExecutionValidationResult | None
    can_revalidate: bool = False


class ExecutionPreflightBlocker(BaseModel):
    error_code: str
    detail: str


class ExecutionProgress(BaseModel):
    head_commit: str | None
    steps: list[ExecutionStepProgress]
    inputs_current: bool
    can_apply_next_step: bool
    preflight_blocker: ExecutionPreflightBlocker | None = None
