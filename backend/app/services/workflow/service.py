"""Transactional workflow state transition service with audit persistence."""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, NotFoundError
from app.db.models.case import IntegrationCase
from app.services.audit.service import ActorType, AuditService
from app.services.workflow.state_machine import (
    WorkflowState,
    get_allowed_transitions,
    parse_workflow_state,
    validate_transition,
)

logger = logging.getLogger(__name__)

EXECUTION_MANAGED_STATES: frozenset[WorkflowState] = frozenset(
    {WorkflowState.EXECUTING, WorkflowState.COMPLETED}
)


class WorkflowService:
    """Coordinate validated IntegrationCase state transitions and workflow history."""

    def __init__(self, db: Session) -> None:
        self._db = db
        self._audit = AuditService(db)

    def get_workflow_overview(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
        include_execution_managed: bool = False,
    ) -> tuple[IntegrationCase, list[WorkflowState]]:
        """Return case state and allowed next transitions within workspace."""
        case = self._db.execute(
            select(IntegrationCase).where(
                IntegrationCase.id == case_id,
                IntegrationCase.workspace_id == workspace_id,
            )
        ).scalar_one_or_none()
        if case is None:
            raise NotFoundError(f"Integration case '{case_id}' was not found.")
        current = parse_workflow_state(case.status)
        allowed = get_allowed_transitions(current)
        if not include_execution_managed:
            allowed = [s for s in allowed if s not in EXECUTION_MANAGED_STATES]
        return case, allowed

    def transition_case(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
        target_state: WorkflowState,
        actor_id: uuid.UUID | None,
        actor_type: ActorType = "user",
        expected_state: WorkflowState | None = None,
        expected_doc_hash: str | None = None,
        expected_commit_sha: str | None = None,
        reason: str | None = None,
        allow_execution_transitions: bool = False,
    ) -> IntegrationCase:
        """Atomically lock, validate, transition, and audit an IntegrationCase."""
        if not allow_execution_transitions and target_state in EXECUTION_MANAGED_STATES:
            existing_case = self._db.execute(
                select(IntegrationCase.id).where(
                    IntegrationCase.id == case_id,
                    IntegrationCase.workspace_id == workspace_id,
                )
            ).scalar_one_or_none()
            if existing_case is not None:
                self._audit.record_standalone_event(
                    actor_type=actor_type,
                    actor_id=actor_id,
                    case_id=case_id,
                    event_type="case.transition_blocked",
                    resource_type="integration_case",
                    resource_id=case_id,
                    details={
                        "target_state": target_state.value,
                        "reason": "execution_service_required",
                    },
                )
            raise ConflictError(
                f"Direct manual transition to '{target_state.value}' is not allowed; "
                "execution and completion transitions require an authorized execution service."
            )
        try:
            case = self._db.execute(
                select(IntegrationCase)
                .where(
                    IntegrationCase.id == case_id,
                    IntegrationCase.workspace_id == workspace_id,
                )
                .with_for_update()
            ).scalar_one_or_none()
            if case is None:
                raise NotFoundError(f"Integration case '{case_id}' was not found.")

            if expected_doc_hash is not None and case.active_doc_hash != expected_doc_hash:
                raise ConflictError("Stale workflow transition: active_doc_hash mismatch.")
            if expected_commit_sha is not None and case.active_commit_sha != expected_commit_sha:
                raise ConflictError("Stale workflow transition: active_commit_sha mismatch.")

            current_state = parse_workflow_state(case.status)
            next_stage = validate_transition(
                current_state=current_state,
                target_state=target_state,
                expected_state=expected_state,
            )

            previous_stage = case.current_stage
            case.status = target_state.value
            case.current_stage = next_stage

            self._audit.record_event(
                actor_type=actor_type,
                actor_id=actor_id,
                case_id=case.id,
                event_type="case.state_transitioned",
                resource_type="integration_case",
                resource_id=case.id,
                details={
                    "from_status": current_state.value,
                    "to_status": target_state.value,
                    "from_stage": previous_stage,
                    "to_stage": next_stage,
                    "reason": reason,
                },
            )
            self._db.commit()
            self._db.refresh(case)
        except Exception:
            self._db.rollback()
            raise

        logger.info(
            "Workflow state transitioned",
            extra={
                "extra_fields": {
                    "case_id": str(case.id),
                    "from_status": current_state.value,
                    "to_status": target_state.value,
                    "to_stage": next_stage,
                }
            },
        )
        return case
