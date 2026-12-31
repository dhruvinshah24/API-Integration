"""Workflow state inspection and transition API endpoints."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import ActorContext, get_current_actor, require_developer_or_admin
from app.db.session import get_db
from app.schemas.workflow import (
    AllowedTransitionInfo,
    WorkflowStateResponse,
    WorkflowTransitionRequest,
)
from app.services.workflow.service import WorkflowService
from app.services.workflow.state_machine import STATE_STAGE_MAP, WorkflowState

router = APIRouter(prefix="/integrations/{case_id}/workflow", tags=["workflow"])


@router.get("", response_model=WorkflowStateResponse)
def get_workflow_state(
    case_id: uuid.UUID,
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> WorkflowStateResponse:
    """Inspect current workflow state, stage, and allowed next transitions."""
    service = WorkflowService(db)
    case, allowed = service.get_workflow_overview(
        case_id=case_id,
        workspace_id=actor.workspace_id,
    )
    return WorkflowStateResponse(
        case_id=case.id,
        status=WorkflowState(case.status),
        current_stage=case.current_stage,
        allowed_transitions=[
            AllowedTransitionInfo(state=state, stage=STATE_STAGE_MAP[state])
            for state in allowed
        ],
        updated_at=case.updated_at,
    )


@router.post("/transitions", response_model=WorkflowStateResponse)
def transition_workflow_state(
    case_id: uuid.UUID,
    payload: WorkflowTransitionRequest,
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> WorkflowStateResponse:
    """Transition an Integration Case along a legal workflow edge."""
    service = WorkflowService(db)
    case = service.transition_case(
        case_id=case_id,
        workspace_id=actor.workspace_id,
        target_state=payload.target_state,
        actor_id=actor.user_id,
        actor_type="user",
        expected_state=payload.expected_state,
        expected_doc_hash=payload.expected_doc_hash,
        expected_commit_sha=payload.expected_commit_sha,
        reason=payload.reason,
    )
    _, allowed = service.get_workflow_overview(
        case_id=case.id,
        workspace_id=actor.workspace_id,
    )
    return WorkflowStateResponse(
        case_id=case.id,
        status=WorkflowState(case.status),
        current_stage=case.current_stage,
        allowed_transitions=[
            AllowedTransitionInfo(state=state, stage=STATE_STAGE_MAP[state])
            for state in allowed
        ],
        updated_at=case.updated_at,
    )
