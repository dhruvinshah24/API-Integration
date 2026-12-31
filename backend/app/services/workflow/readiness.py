"""Shared transactional workflow readiness reconciliation for independent doc/repo pipelines."""

from __future__ import annotations

import uuid

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.db.models.case import IntegrationCase
from app.db.models.documentation import ServiceSpecification
from app.db.models.planning import GapMatrixRecord, IntegrationPlan, PlanApproval
from app.db.models.repository import CapabilityMapRecord
from app.services.audit.service import ActorType, AuditService
from app.services.workflow.state_machine import WorkflowState, validate_transition


def transition_case_in_transaction(
    session: Session,
    *,
    case: IntegrationCase,
    target_state: WorkflowState,
    actor_type: ActorType,
    actor_id: uuid.UUID | None,
    reason: str,
) -> None:
    """Validate and apply an in-transaction workflow state transition with audit trail."""
    current = WorkflowState(case.status)
    prev_stage = case.current_stage
    next_stage = validate_transition(current_state=current, target_state=target_state)
    case.status = target_state.value
    case.current_stage = next_stage
    AuditService(session).record_event(
        actor_type=actor_type,
        actor_id=actor_id,
        case_id=case.id,
        event_type="case.state_transitioned",
        resource_type="integration_case",
        resource_id=case.id,
        details={
            "from_status": current.value,
            "to_status": target_state.value,
            "from_stage": prev_stage,
            "to_stage": next_stage,
            "reason": reason,
        },
    )


def invalidate_stale_integration_plans(
    session: Session,
    *,
    case: IntegrationCase,
    actor_type: ActorType,
    actor_id: uuid.UUID | None,
    reason: str,
    active_doc_hash: str | None = None,
    active_snapshot_hash: str | None = None,
    service_spec_version: int | None = None,
    service_spec_fingerprint: str | None = None,
    capability_map_version: int | None = None,
    active_gap_matrix_id: uuid.UUID | None = None,
    active_gap_matrix_version: int | None = None,
    active_gap_fingerprint: str | None = None,
    force_invalidate_if_gap_stale: bool = False,
) -> bool:
    """Mark mismatched current IntegrationPlan rows stale and clear active_plan_version."""
    active_plans = list(
        session.execute(
            select(IntegrationPlan).where(
                IntegrationPlan.case_id == case.id,
                or_(
                    IntegrationPlan.is_current.is_(True),
                    IntegrationPlan.status.in_(
                        ("ready_for_review", "awaiting_approval", "approved", "changes_requested")
                    ),
                ),
            )
        ).scalars()
    )
    stale_flagged = False
    for plan in active_plans:
        doc_mismatch = (
            (active_doc_hash is not None and plan.doc_bundle_hash != active_doc_hash)
            or (
                service_spec_version is not None
                and plan.service_spec_version != service_spec_version
            )
            or (
                service_spec_fingerprint is not None
                and plan.service_spec_fingerprint != service_spec_fingerprint
            )
        )
        repo_mismatch = (
            active_snapshot_hash is not None and plan.snapshot_hash != active_snapshot_hash
        ) or (
            capability_map_version is not None
            and plan.capability_map_version != capability_map_version
        )
        gap_mismatch = (
            (active_gap_matrix_id is not None and plan.gap_matrix_id != active_gap_matrix_id)
            or (
                active_gap_matrix_version is not None
                and plan.gap_matrix_version != active_gap_matrix_version
            )
            or (
                active_gap_fingerprint is not None
                and plan.gap_input_fingerprint != active_gap_fingerprint
            )
        )
        if not (force_invalidate_if_gap_stale or doc_mismatch or repo_mismatch or gap_mismatch):
            continue
        prev_status = plan.status
        plan.status = "stale"
        plan.is_current = False
        stale_flagged = True
        AuditService(session).record_event(
            actor_type=actor_type,
            actor_id=actor_id,
            case_id=case.id,
            event_type="plan.invalidated",
            resource_type="integration_plan",
            resource_id=plan.id,
            details={
                "version": plan.version,
                "previous_status": prev_status,
                "reason": reason,
                "gap_matrix_id": str(plan.gap_matrix_id),
                "gap_matrix_version": plan.gap_matrix_version,
                "previous_doc_hash": plan.doc_bundle_hash,
                "new_doc_hash": active_doc_hash,
                "previous_snapshot_hash": plan.snapshot_hash,
                "new_snapshot_hash": active_snapshot_hash,
            },
        )
        if prev_status == "approved":
            approved_entries = list(
                session.execute(
                    select(PlanApproval).where(
                        PlanApproval.plan_id == plan.id,
                        PlanApproval.decision == "approved",
                    )
                ).scalars()
            )
            for approval in approved_entries:
                AuditService(session).record_event(
                    actor_type=actor_type,
                    actor_id=actor_id,
                    case_id=case.id,
                    event_type="plan.approval_invalidated",
                    resource_type="plan_approval",
                    resource_id=approval.id,
                    details={
                        "plan_id": str(plan.id),
                        "plan_version": plan.version,
                        "approval_digest": approval.approval_digest,
                        "reason": reason,
                        "previous_doc_hash": plan.doc_bundle_hash,
                        "new_doc_hash": active_doc_hash,
                        "previous_snapshot_hash": plan.snapshot_hash,
                        "new_snapshot_hash": active_snapshot_hash,
                    },
                )

    if stale_flagged:
        case.active_plan_version = None
    return stale_flagged


def invalidate_stale_gap_matrices(
    session: Session,
    *,
    case: IntegrationCase,
    actor_type: ActorType,
    actor_id: uuid.UUID | None,
    reason: str,
    active_doc_hash: str | None = None,
    active_snapshot_hash: str | None = None,
    service_spec_version: int | None = None,
    capability_map_version: int | None = None,
) -> bool:
    """Mark any mismatched current GapMatrixRecord & dependent IntegrationPlans stale."""
    current_gaps = list(
        session.execute(
            select(GapMatrixRecord).where(
                GapMatrixRecord.case_id == case.id,
                GapMatrixRecord.is_current.is_(True),
                GapMatrixRecord.analysis_status == "valid",
            )
        ).scalars()
    )
    stale_flagged = False
    for gap in current_gaps:
        doc_mismatch = (active_doc_hash is not None and gap.doc_bundle_hash != active_doc_hash) or (
            service_spec_version is not None and gap.service_spec_version != service_spec_version
        )
        repo_mismatch = (
            active_snapshot_hash is not None and gap.snapshot_hash != active_snapshot_hash
        ) or (
            capability_map_version is not None
            and gap.capability_map_version != capability_map_version
        )
        if not (doc_mismatch or repo_mismatch):
            continue
        gap.analysis_status = "stale"
        gap.is_current = False
        stale_flagged = True
        AuditService(session).record_event(
            actor_type=actor_type,
            actor_id=actor_id,
            case_id=case.id,
            event_type="gap_matrix.invalidated",
            resource_type="gap_matrix",
            resource_id=gap.id,
            details={
                "version": gap.version,
                "reason": reason,
                "previous_doc_hash": gap.doc_bundle_hash,
                "new_doc_hash": active_doc_hash,
                "previous_snapshot_hash": gap.snapshot_hash,
                "new_snapshot_hash": active_snapshot_hash,
            },
        )

    plan_invalidated = invalidate_stale_integration_plans(
        session,
        case=case,
        actor_type=actor_type,
        actor_id=actor_id,
        reason=reason,
        active_doc_hash=active_doc_hash,
        active_snapshot_hash=active_snapshot_hash,
        service_spec_version=service_spec_version,
        capability_map_version=capability_map_version,
        force_invalidate_if_gap_stale=stale_flagged,
    )

    if plan_invalidated and case.status in {
        WorkflowState.PLAN_READY.value,
        WorkflowState.AWAITING_APPROVAL.value,
        WorkflowState.APPROVED.value,
    }:
        transition_case_in_transaction(
            session,
            case=case,
            target_state=WorkflowState.STALE,
            actor_type=actor_type,
            actor_id=actor_id,
            reason=f"Previous IntegrationPlan marked stale ({reason})",
        )
        return True

    if stale_flagged and case.status == WorkflowState.GAPS_IDENTIFIED.value:
        transition_case_in_transaction(
            session,
            case=case,
            target_state=WorkflowState.REPO_ANALYSED,
            actor_type=actor_type,
            actor_id=actor_id,
            reason=f"Previous GapMatrix marked stale ({reason})",
        )
    return stale_flagged or plan_invalidated


def reconcile_case_readiness(
    session: Session,
    *,
    case_id: uuid.UUID,
    actor_type: ActorType = "worker",
    actor_id: uuid.UUID | None = None,
    trigger_reason: str,
) -> bool:
    """Lock the case and reconcile workflow readiness when ServiceSpec & CapabilityMap exist.

    Safe under both docs-first and repo-first execution orders, worker retries, and
    concurrent documentation + repository workers (serialized by `SELECT ... FOR UPDATE`).
    Returns True if any workflow state transition was applied.
    """
    case = session.execute(
        select(IntegrationCase)
        .where(IntegrationCase.id == case_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if case is None:
        return False

    if case.status in {WorkflowState.CANCELLED.value, WorkflowState.FAILED.value}:
        return False

    latest_spec = session.execute(
        select(ServiceSpecification)
        .where(ServiceSpecification.case_id == case_id)
        .order_by(ServiceSpecification.version.desc())
        .limit(1)
    ).scalar_one_or_none()

    latest_cap = session.execute(
        select(CapabilityMapRecord)
        .where(CapabilityMapRecord.case_id == case_id)
        .order_by(CapabilityMapRecord.version.desc())
        .limit(1)
    ).scalar_one_or_none()

    transitioned = False

    if latest_spec is not None:
        case.active_doc_hash = latest_spec.doc_bundle_hash
    if latest_cap is not None:
        case.active_commit_sha = latest_cap.snapshot_hash

    if latest_spec is not None and case.status == WorkflowState.DOCS_INGESTED.value:
        transition_case_in_transaction(
            session,
            case=case,
            target_state=WorkflowState.SPEC_READY,
            actor_type=actor_type,
            actor_id=actor_id,
            reason=f"ServiceSpecification v{latest_spec.version} available ({trigger_reason})",
        )
        transitioned = True

    if (
        latest_spec is not None
        and latest_cap is not None
        and case.status == WorkflowState.SPEC_READY.value
    ):
        transition_case_in_transaction(
            session,
            case=case,
            target_state=WorkflowState.REPO_ANALYSED,
            actor_type=actor_type,
            actor_id=actor_id,
            reason=(
                f"Both ServiceSpecification v{latest_spec.version} and "
                f"CapabilityMap v{latest_cap.version} are ready ({trigger_reason})"
            ),
        )
        transitioned = True

    if (
        latest_spec is not None
        and latest_cap is not None
        and invalidate_stale_gap_matrices(
            session,
            case=case,
            actor_type=actor_type,
            actor_id=actor_id,
            reason=trigger_reason,
            active_doc_hash=latest_spec.doc_bundle_hash,
            active_snapshot_hash=latest_cap.snapshot_hash,
            service_spec_version=latest_spec.version,
            capability_map_version=latest_cap.version,
        )
    ):
        transitioned = True

    return transitioned
