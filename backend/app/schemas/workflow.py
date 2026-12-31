"""Pydantic schemas for workflow state inspection and transitions."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.services.workflow.state_machine import WorkflowState


class WorkflowTransitionRequest(BaseModel):
    """Request to transition an Integration Case to a new workflow state."""

    model_config = ConfigDict(extra="forbid")

    target_state: WorkflowState
    expected_state: WorkflowState | None = None
    expected_doc_hash: str | None = Field(default=None, max_length=64)
    expected_commit_sha: str | None = Field(default=None, max_length=64)
    reason: str | None = Field(default=None, max_length=500)


class AllowedTransitionInfo(BaseModel):
    """Description of a legal next workflow state."""

    state: WorkflowState
    stage: int


class WorkflowStateResponse(BaseModel):
    """Current workflow state, stage, and legal transitions for a case."""

    case_id: uuid.UUID
    status: WorkflowState
    current_stage: int
    allowed_transitions: list[AllowedTransitionInfo]
    updated_at: datetime
