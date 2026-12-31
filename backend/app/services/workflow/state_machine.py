"""Explicit workflow state machine for the 10-stage integration pipeline."""

from __future__ import annotations

from enum import StrEnum

from app.core.errors import ConflictError


class WorkflowState(StrEnum):
    """Explicit IntegrationCase workflow states."""

    INTAKE = "intake"
    NEEDS_CLARIFICATION = "needs_clarification"
    DOCS_INGESTED = "docs_ingested"
    SPEC_READY = "spec_ready"
    REPO_ANALYSED = "repo_analysed"
    GAPS_IDENTIFIED = "gaps_identified"
    PLAN_READY = "plan_ready"
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVED = "approved"
    STALE = "stale"
    EXECUTING = "executing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


STATE_STAGE_MAP: dict[WorkflowState, int] = {
    WorkflowState.INTAKE: 1,
    WorkflowState.NEEDS_CLARIFICATION: 1,
    WorkflowState.DOCS_INGESTED: 2,
    WorkflowState.SPEC_READY: 3,
    WorkflowState.REPO_ANALYSED: 4,
    WorkflowState.GAPS_IDENTIFIED: 5,
    WorkflowState.PLAN_READY: 6,
    WorkflowState.AWAITING_APPROVAL: 7,
    WorkflowState.APPROVED: 7,
    WorkflowState.STALE: 7,
    WorkflowState.EXECUTING: 8,
    WorkflowState.COMPLETED: 10,
    WorkflowState.FAILED: 1,
    WorkflowState.CANCELLED: 1,
}

# Explicit directed transition graph. No arbitrary jumps or self-transitions allowed.
ALLOWED_TRANSITIONS: dict[WorkflowState, frozenset[WorkflowState]] = {
    WorkflowState.INTAKE: frozenset(
        {
            WorkflowState.NEEDS_CLARIFICATION,
            WorkflowState.DOCS_INGESTED,
            WorkflowState.FAILED,
            WorkflowState.CANCELLED,
        }
    ),
    WorkflowState.NEEDS_CLARIFICATION: frozenset(
        {
            WorkflowState.INTAKE,
            WorkflowState.DOCS_INGESTED,
            WorkflowState.PLAN_READY,
            WorkflowState.AWAITING_APPROVAL,
            WorkflowState.FAILED,
            WorkflowState.CANCELLED,
        }
    ),
    WorkflowState.DOCS_INGESTED: frozenset(
        {
            WorkflowState.SPEC_READY,
            WorkflowState.NEEDS_CLARIFICATION,
            WorkflowState.FAILED,
            WorkflowState.CANCELLED,
        }
    ),
    WorkflowState.SPEC_READY: frozenset(
        {
            WorkflowState.REPO_ANALYSED,
            WorkflowState.NEEDS_CLARIFICATION,
            WorkflowState.FAILED,
            WorkflowState.CANCELLED,
        }
    ),
    WorkflowState.REPO_ANALYSED: frozenset(
        {
            WorkflowState.GAPS_IDENTIFIED,
            WorkflowState.FAILED,
            WorkflowState.CANCELLED,
        }
    ),
    WorkflowState.GAPS_IDENTIFIED: frozenset(
        {
            WorkflowState.REPO_ANALYSED,
            WorkflowState.PLAN_READY,
            WorkflowState.NEEDS_CLARIFICATION,
            WorkflowState.FAILED,
            WorkflowState.CANCELLED,
        }
    ),
    WorkflowState.PLAN_READY: frozenset(
        {
            WorkflowState.AWAITING_APPROVAL,
            WorkflowState.NEEDS_CLARIFICATION,
            WorkflowState.STALE,
            WorkflowState.FAILED,
            WorkflowState.CANCELLED,
        }
    ),
    WorkflowState.AWAITING_APPROVAL: frozenset(
        {
            WorkflowState.APPROVED,
            WorkflowState.STALE,
            WorkflowState.PLAN_READY,
            WorkflowState.NEEDS_CLARIFICATION,
            WorkflowState.FAILED,
            WorkflowState.CANCELLED,
        }
    ),
    WorkflowState.APPROVED: frozenset(
        {
            WorkflowState.EXECUTING,
            WorkflowState.STALE,
            WorkflowState.AWAITING_APPROVAL,
            WorkflowState.FAILED,
            WorkflowState.CANCELLED,
        }
    ),
    WorkflowState.STALE: frozenset(
        {
            WorkflowState.DOCS_INGESTED,
            WorkflowState.REPO_ANALYSED,
            WorkflowState.GAPS_IDENTIFIED,
            WorkflowState.PLAN_READY,
            WorkflowState.AWAITING_APPROVAL,
            WorkflowState.FAILED,
            WorkflowState.CANCELLED,
        }
    ),
    WorkflowState.EXECUTING: frozenset(
        {
            WorkflowState.COMPLETED,
            WorkflowState.FAILED,
            WorkflowState.APPROVED,
        }
    ),
    WorkflowState.COMPLETED: frozenset(),
    WorkflowState.FAILED: frozenset(
        {
            WorkflowState.INTAKE,
            WorkflowState.DOCS_INGESTED,
            WorkflowState.SPEC_READY,
            WorkflowState.REPO_ANALYSED,
            WorkflowState.GAPS_IDENTIFIED,
            WorkflowState.PLAN_READY,
            WorkflowState.AWAITING_APPROVAL,
            WorkflowState.APPROVED,
            WorkflowState.CANCELLED,
        }
    ),
    WorkflowState.CANCELLED: frozenset(
        {
            WorkflowState.INTAKE,
        }
    ),
}


def parse_workflow_state(raw_state: str) -> WorkflowState:
    """Convert raw string to WorkflowState or raise ConflictError if unknown."""
    try:
        return WorkflowState(raw_state)
    except ValueError as exc:
        raise ConflictError(f"Unknown workflow state: {raw_state!r}.") from exc


def get_allowed_transitions(current_state: WorkflowState) -> list[WorkflowState]:
    """Return sorted list of legal next workflow states from current_state."""
    return sorted(ALLOWED_TRANSITIONS[current_state], key=lambda s: (STATE_STAGE_MAP[s], s.value))


def validate_transition(
    *,
    current_state: WorkflowState,
    target_state: WorkflowState,
    expected_state: WorkflowState | None = None,
) -> int:
    """Validate optimistic state guard and transition legality, returning target stage."""
    if expected_state is not None and current_state != expected_state:
        raise ConflictError(
            f"Stale workflow state: expected '{expected_state.value}', "
            f"but current state is '{current_state.value}'."
        )

    if target_state not in ALLOWED_TRANSITIONS[current_state]:
        raise ConflictError(
            f"Illegal workflow transition from '{current_state.value}' "
            f"to '{target_state.value}'."
        )

    if target_state in {WorkflowState.FAILED, WorkflowState.CANCELLED}:
        # Preserve the stage where failure or cancellation occurred unless caller resets to intake.
        return STATE_STAGE_MAP[current_state]
    return STATE_STAGE_MAP[target_state]
