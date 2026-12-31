"""Unit tests for the explicit workflow state machine and transaction rollbacks."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.core.errors import ConflictError
from app.db.models.case import IntegrationCase
from app.db.models.job import Job
from app.schemas.job import JobCreateRequest, JobStatus, JobType
from app.services.jobs.service import JobService
from app.services.workflow.service import WorkflowService
from app.services.workflow.state_machine import (
    ALLOWED_TRANSITIONS,
    STATE_STAGE_MAP,
    WorkflowState,
    get_allowed_transitions,
    validate_transition,
)


def test_every_workflow_state_has_stage_and_transition_entry() -> None:
    """All WorkflowState enum members exist in both STATE_STAGE_MAP and ALLOWED_TRANSITIONS."""
    for state in WorkflowState:
        assert state in STATE_STAGE_MAP
        assert 1 <= STATE_STAGE_MAP[state] <= 10
        assert state in ALLOWED_TRANSITIONS
        # No self-transitions permitted
        assert state not in ALLOWED_TRANSITIONS[state]


def test_valid_happy_path_and_recovery_transitions() -> None:
    """Happy-path 10-stage sequence and recovery edges validate cleanly."""
    happy_path = [
        (WorkflowState.INTAKE, WorkflowState.DOCS_INGESTED, 2),
        (WorkflowState.DOCS_INGESTED, WorkflowState.SPEC_READY, 3),
        (WorkflowState.SPEC_READY, WorkflowState.REPO_ANALYSED, 4),
        (WorkflowState.REPO_ANALYSED, WorkflowState.GAPS_IDENTIFIED, 5),
        (WorkflowState.GAPS_IDENTIFIED, WorkflowState.PLAN_READY, 6),
        (WorkflowState.PLAN_READY, WorkflowState.AWAITING_APPROVAL, 7),
        (WorkflowState.AWAITING_APPROVAL, WorkflowState.APPROVED, 7),
        (WorkflowState.APPROVED, WorkflowState.EXECUTING, 8),
        (WorkflowState.EXECUTING, WorkflowState.COMPLETED, 10),
    ]
    for current, target, expected_stage in happy_path:
        stage = validate_transition(current_state=current, target_state=target)
        assert stage == expected_stage

    # Failure preserves current stage; recovery restores target stage
    assert (
        validate_transition(
            current_state=WorkflowState.REPO_ANALYSED,
            target_state=WorkflowState.FAILED,
        )
        == 4
    )
    assert (
        validate_transition(
            current_state=WorkflowState.FAILED,
            target_state=WorkflowState.REPO_ANALYSED,
        )
        == 4
    )


def test_illegal_and_stale_transitions_raise_conflict() -> None:
    """Illegal jumps, self-transitions, terminal exits, and stale expected_state fail."""
    illegal_pairs = [
        (WorkflowState.INTAKE, WorkflowState.APPROVED),
        (WorkflowState.INTAKE, WorkflowState.EXECUTING),
        (WorkflowState.INTAKE, WorkflowState.COMPLETED),
        (WorkflowState.INTAKE, WorkflowState.INTAKE),
        (WorkflowState.DOCS_INGESTED, WorkflowState.APPROVED),
        (WorkflowState.COMPLETED, WorkflowState.INTAKE),
        (WorkflowState.COMPLETED, WorkflowState.STALE),
        (WorkflowState.CANCELLED, WorkflowState.EXECUTING),
    ]
    for current, target in illegal_pairs:
        with pytest.raises(ConflictError):
            validate_transition(current_state=current, target_state=target)

    with pytest.raises(ConflictError, match="Stale workflow state"):
        validate_transition(
            current_state=WorkflowState.DOCS_INGESTED,
            target_state=WorkflowState.SPEC_READY,
            expected_state=WorkflowState.INTAKE,
        )


def test_get_allowed_transitions_returns_sorted_legal_targets() -> None:
    """Allowed transitions for completed are empty and intake targets are bounded."""
    assert get_allowed_transitions(WorkflowState.COMPLETED) == []
    assert set(get_allowed_transitions(WorkflowState.INTAKE)) == {
        WorkflowState.NEEDS_CLARIFICATION,
        WorkflowState.DOCS_INGESTED,
        WorkflowState.FAILED,
        WorkflowState.CANCELLED,
    }


def test_workflow_transition_rolls_back_on_commit_error() -> None:
    """WorkflowService rolls back transaction if commit fails."""
    case = IntegrationCase(
        id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        created_by=uuid.uuid4(),
        title="Test",
        goal="Test rollback",
        status=WorkflowState.INTAKE.value,
        current_stage=1,
    )
    mock_db = MagicMock()
    mock_db.execute.return_value.scalar_one_or_none.return_value = case
    mock_db.commit.side_effect = SQLAlchemyError("simulated failure")

    service = WorkflowService(mock_db)
    with pytest.raises(SQLAlchemyError):
        service.transition_case(
            case_id=case.id,
            workspace_id=case.workspace_id,
            target_state=WorkflowState.DOCS_INGESTED,
            actor_id=case.created_by,
        )

    mock_db.rollback.assert_called_once()


def test_job_service_rolls_back_on_commit_error() -> None:
    """JobService rolls back both Job and IdempotencyKey if commit fails."""
    case = IntegrationCase(
        id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        created_by=uuid.uuid4(),
        title="Test",
        goal="Test job rollback",
        status=WorkflowState.INTAKE.value,
        current_stage=1,
    )
    mock_db = MagicMock()

    def _populate_defaults(obj: object) -> None:
        if isinstance(obj, Job):
            if obj.id is None:
                obj.id = uuid.uuid4()
            if obj.created_at is None:
                obj.created_at = datetime.now(UTC)

    mock_db.add.side_effect = _populate_defaults
    # First scalar_one_or_none is idempotency lookup (None), second is locked case
    mock_db.execute.return_value.scalar_one_or_none.side_effect = [None, case]
    mock_db.commit.side_effect = SQLAlchemyError("simulated job commit failure")

    service = JobService(mock_db)
    with pytest.raises(SQLAlchemyError):
        service.create_job_idempotent(
            case_id=case.id,
            workspace_id=case.workspace_id,
            actor_id=case.created_by,
            endpoint=f"/api/v1/integrations/{case.id}/jobs",
            idempotency_key="rollback-key",
            payload=JobCreateRequest(job_type=JobType.DUMMY_NOOP),
        )

    mock_db.rollback.assert_called_once()


def test_job_transition_stale_status_and_attempt_exhaustion() -> None:
    """JobService rejects stale expected_status and exhausted max_attempts."""
    job = Job(
        id=uuid.uuid4(),
        case_id=uuid.uuid4(),
        created_by=uuid.uuid4(),
        job_type=JobType.DUMMY_NOOP.value,
        status=JobStatus.QUEUED.value,
        attempts=3,
        max_attempts=3,
    )
    mock_db = MagicMock()
    mock_db.execute.return_value.scalar_one_or_none.return_value = job
    service = JobService(mock_db)

    with pytest.raises(ConflictError, match="Stale job transition"):
        service.transition_job_status(
            job_id=job.id,
            workspace_id=uuid.uuid4(),
            target_status=JobStatus.RUNNING,
            actor_type="worker",
            expected_status=JobStatus.FAILED,
        )

    with pytest.raises(ConflictError, match="exhausted max_attempts"):
        service.transition_job_status(
            job_id=job.id,
            workspace_id=uuid.uuid4(),
            target_status=JobStatus.RUNNING,
            actor_type="worker",
            increment_attempt=True,
        )


def test_workflow_service_blocks_manual_execution_and_completion_transitions() -> None:
    """Generic manual transitions into executing or completed are blocked with ConflictError."""
    case = IntegrationCase(
        id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        created_by=uuid.uuid4(),
        title="Execution Guard Case",
        goal="Prevent manual execution bypass",
        status=WorkflowState.APPROVED.value,
        current_stage=7,
    )
    mock_db = MagicMock()
    mock_db.execute.return_value.scalar_one_or_none.return_value = case
    service = WorkflowService(mock_db)

    _curr, allowed_manual = service.get_workflow_overview(
        case_id=case.id,
        workspace_id=case.workspace_id,
    )
    assert WorkflowState.EXECUTING not in allowed_manual
    assert WorkflowState.COMPLETED not in allowed_manual

    for blocked in (WorkflowState.EXECUTING, WorkflowState.COMPLETED):
        with pytest.raises(ConflictError, match="authorized execution service"):
            service.transition_case(
                case_id=case.id,
                workspace_id=case.workspace_id,
                target_state=blocked,
                actor_id=case.created_by,
            )

    # Reserved execution-service path still follows legal state-machine edges when enabled
    service.transition_case(
        case_id=case.id,
        workspace_id=case.workspace_id,
        target_state=WorkflowState.EXECUTING,
        actor_id=case.created_by,
        allow_execution_transitions=True,
    )
    assert case.status == WorkflowState.EXECUTING.value
    assert case.current_stage == 8
