"""Transactional plan submission, human review decisions, and immutable approval ledger."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import ConflictError, NotFoundError, ValidationDomainError
from app.core.logging import correlation_id_var, redact_string
from app.db.models.case import IntegrationCase
from app.db.models.documentation import DocumentationSource, ServiceSpecification
from app.db.models.planning import (
    GapMatrixRecord,
    IntegrationPlan,
    PlanApproval,
    PlanStep,
)
from app.db.models.repository import CapabilityMapRecord, RepositorySource
from app.schemas.ai import (
    IntegrationPlanDraft,
    IntegrationPlanResponse,
    IntegrationPlanSummary,
    PlanApprovalResponse,
    PlanDecisionType,
    PlanStepCommentRequest,
    PlanStepResponse,
)
from app.services.ai.validator import _RAW_SECRET_VALUE_RE
from app.services.audit.service import AuditService
from app.services.idempotency.service import IdempotencyService, compute_request_hash
from app.services.planning.requirement_extractor import canonical_sha256
from app.services.planning.service import compute_service_spec_fingerprint
from app.services.workflow.readiness import invalidate_stale_integration_plans
from app.services.workflow.state_machine import WorkflowState, validate_transition


def compute_plan_content_hash(plan_json: dict[str, Any]) -> str:
    """Compute canonical SHA-256 digest over validated IntegrationPlan JSON."""
    return canonical_sha256(plan_json)


def compute_approval_digest(
    *,
    case_id: uuid.UUID,
    workspace_id: uuid.UUID,
    plan_id: uuid.UUID,
    plan_version: int,
    plan_content_hash: str,
    gap_matrix_id: uuid.UUID,
    gap_matrix_version: int,
    gap_input_fingerprint: str,
    service_spec_version: int,
    service_spec_fingerprint: str,
    doc_bundle_hash: str,
    capability_map_version: int,
    snapshot_hash: str,
) -> str:
    """Cryptographically bind an approval decision to plan version & upstream fingerprints."""
    return canonical_sha256(
        {
            "case_id": str(case_id),
            "workspace_id": str(workspace_id),
            "plan_id": str(plan_id),
            "plan_version": plan_version,
            "plan_content_hash": plan_content_hash,
            "gap_matrix_id": str(gap_matrix_id),
            "gap_matrix_version": gap_matrix_version,
            "gap_input_fingerprint": gap_input_fingerprint,
            "service_spec_version": service_spec_version,
            "service_spec_fingerprint": service_spec_fingerprint,
            "doc_bundle_hash": doc_bundle_hash,
            "capability_map_version": capability_map_version,
            "snapshot_hash": snapshot_hash,
        }
    )


class PlanApprovalService:
    """Coordinate plan submission, human review decisions, stale checks, and history reads."""

    def __init__(self, db: Session, settings: Settings) -> None:
        self._db = db
        self._settings = settings
        self._audit = AuditService(db)
        self._idempotency = IdempotencyService(db)

    def _get_case_locked(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
    ) -> IntegrationCase:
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
        return case

    def check_plan_freshness(
        self,
        *,
        case: IntegrationCase,
        plan: IntegrationPlan,
    ) -> tuple[bool, str | None]:
        """Verify plan remains aligned with current active docs, repo, and GapMatrix."""
        if plan.status in {"stale", "invalid"}:
            return False, f"IntegrationPlan v{plan.version} is already {plan.status}."

        unanalysed_docs = (
            self._db.execute(
                select(DocumentationSource.id).where(
                    DocumentationSource.case_id == case.id,
                    DocumentationSource.parse_status == "uploaded",
                )
            ).first()
            is not None
        )
        if unanalysed_docs:
            return False, "New documentation sources await analysis since plan generation."

        latest_spec = self._db.execute(
            select(ServiceSpecification)
            .where(ServiceSpecification.case_id == case.id)
            .order_by(ServiceSpecification.version.desc())
            .limit(1)
        ).scalar_one_or_none()
        if latest_spec is None:
            return False, "Active ServiceSpecification is missing."
        if (
            latest_spec.id != plan.service_spec_id
            or latest_spec.version != plan.service_spec_version
            or latest_spec.doc_bundle_hash != plan.doc_bundle_hash
            or compute_service_spec_fingerprint(latest_spec) != plan.service_spec_fingerprint
            or (case.active_doc_hash is not None and case.active_doc_hash != plan.doc_bundle_hash)
        ):
            return (
                False,
                "ServiceSpecification or documentation bundle changed since plan generation.",
            )

        latest_cap = self._db.execute(
            select(CapabilityMapRecord)
            .where(CapabilityMapRecord.case_id == case.id)
            .order_by(CapabilityMapRecord.version.desc())
            .limit(1)
        ).scalar_one_or_none()
        if latest_cap is None:
            return False, "Active CapabilityMap is missing."
        repo_row = self._db.get(RepositorySource, latest_cap.repository_source_id)
        if repo_row is None or repo_row.analysis_status != "analysed":
            return False, "Repository snapshot is not analysed."
        if (
            latest_cap.id != plan.capability_map_id
            or latest_cap.version != plan.capability_map_version
            or latest_cap.snapshot_hash != plan.snapshot_hash
            or (case.active_commit_sha is not None and case.active_commit_sha != plan.snapshot_hash)
        ):
            return False, "Repository snapshot or CapabilityMap changed since plan generation."

        current_gap = self._db.execute(
            select(GapMatrixRecord)
            .where(
                GapMatrixRecord.case_id == case.id,
                GapMatrixRecord.is_current.is_(True),
                GapMatrixRecord.analysis_status == "valid",
            )
            .order_by(GapMatrixRecord.version.desc())
            .limit(1)
        ).scalar_one_or_none()
        if current_gap is None:
            return False, "No valid current GapMatrix exists for this plan."
        if (
            current_gap.id != plan.gap_matrix_id
            or current_gap.version != plan.gap_matrix_version
            or current_gap.input_fingerprint != plan.gap_input_fingerprint
        ):
            return False, "GapMatrix changed or was replaced since plan generation."

        return True, None

    def _invalidate_stale_on_review_attempt(
        self,
        *,
        case: IntegrationCase,
        plan: IntegrationPlan,
        actor_id: uuid.UUID,
        reason: str,
        failure_stage: str,
    ) -> None:
        """Persist stale invalidation and audit failure cleanly before raising 409 Conflict."""
        if plan.is_current or plan.status in {
            "ready_for_review",
            "awaiting_approval",
            "approved",
            "changes_requested",
        }:
            invalidate_stale_integration_plans(
                self._db,
                case=case,
                actor_type="user",
                actor_id=actor_id,
                reason=reason,
                force_invalidate_if_gap_stale=True,
            )
            if case.status in {
                WorkflowState.PLAN_READY.value,
                WorkflowState.AWAITING_APPROVAL.value,
                WorkflowState.APPROVED.value,
            }:
                prev_status = case.status
                prev_stage = case.current_stage
                next_stage = validate_transition(
                    current_state=WorkflowState(prev_status),
                    target_state=WorkflowState.STALE,
                )
                case.status = WorkflowState.STALE.value
                case.current_stage = next_stage
                self._audit.record_event(
                    actor_type="user",
                    actor_id=actor_id,
                    case_id=case.id,
                    event_type="case.state_transitioned",
                    resource_type="integration_case",
                    resource_id=case.id,
                    details={
                        "from_status": prev_status,
                        "to_status": case.status,
                        "from_stage": prev_stage,
                        "to_stage": next_stage,
                        "reason": f"Plan v{plan.version} invalidated at {failure_stage}: {reason}",
                    },
                )

        self._audit.record_event(
            actor_type="user",
            actor_id=actor_id,
            case_id=case.id,
            event_type="plan.approval_failed",
            resource_type="integration_plan",
            resource_id=plan.id,
            details={
                "version": plan.version,
                "stage": failure_stage,
                "reason": reason,
            },
        )
        self._db.commit()

    def build_plan_summary(
        self,
        *,
        case: IntegrationCase,
        plan: IntegrationPlan,
        fresh_against_upstream: bool | None = None,
    ) -> IntegrationPlanSummary:
        """Serialize IntegrationPlanSummary including dynamic stale & applicability state."""
        if fresh_against_upstream is None:
            fresh_against_upstream, _ = self.check_plan_freshness(case=case, plan=plan)
        is_stale = plan.status == "stale" or (plan.is_current and not fresh_against_upstream)
        applicable = (
            plan.status == "approved"
            and plan.is_current
            and fresh_against_upstream
            and not is_stale
        )
        plan_data = plan.plan_json if isinstance(plan.plan_json, dict) else {}
        summary_text = str(plan_data.get("executive_summary") or "")
        steps_raw = plan_data.get("api_integration_steps")
        questions_raw = plan_data.get("open_questions")
        return IntegrationPlanSummary(
            id=plan.id,
            workspace_id=plan.workspace_id,
            case_id=plan.case_id,
            version=plan.version,
            gap_matrix_id=plan.gap_matrix_id,
            gap_matrix_version=plan.gap_matrix_version,
            service_spec_id=plan.service_spec_id,
            service_spec_version=plan.service_spec_version,
            capability_map_id=plan.capability_map_id,
            capability_map_version=plan.capability_map_version,
            gap_input_fingerprint=plan.gap_input_fingerprint,
            service_spec_fingerprint=plan.service_spec_fingerprint,
            doc_bundle_hash=plan.doc_bundle_hash,
            snapshot_hash=plan.snapshot_hash,
            ai_plan_run_id=plan.ai_plan_run_id,
            created_by_job_id=plan.created_by_job_id,
            provider=plan.provider,
            model_name=plan.model_name,
            prompt_template_id=plan.prompt_template_id,
            prompt_template_version=plan.prompt_template_version,
            primary_framework=plan.primary_framework,
            status=plan.status,
            is_current=plan.is_current,
            is_stale=is_stale,
            submitted_by=plan.submitted_by,
            submitted_at=plan.submitted_at,
            submission_correlation_id=plan.submission_correlation_id,
            latest_decision=plan.latest_decision,
            latest_decision_by=plan.latest_decision_by,
            latest_decision_at=plan.latest_decision_at,
            latest_decision_reason=plan.latest_decision_reason,
            approval_applicable_to_current_inputs=applicable,
            executive_summary=summary_text,
            steps_count=len(steps_raw) if isinstance(steps_raw, list) else 0,
            open_questions_count=len(questions_raw) if isinstance(questions_raw, list) else 0,
            generated_at=plan.generated_at,
            created_at=plan.created_at,
            updated_at=plan.updated_at,
        )

    def build_plan_response(
        self,
        *,
        case: IntegrationCase,
        plan: IntegrationPlan,
        steps: list[PlanStep],
        approvals: list[PlanApproval],
    ) -> IntegrationPlanResponse:
        """Serialize full IntegrationPlanResponse with normalized steps and immutable ledger."""
        fresh, _ = self.check_plan_freshness(case=case, plan=plan)
        is_stale = plan.status == "stale" or (plan.is_current and not fresh)
        applicable = plan.status == "approved" and plan.is_current and fresh and not is_stale
        draft = IntegrationPlanDraft.model_validate(plan.plan_json)
        content_hash = compute_plan_content_hash(plan.plan_json)

        approval_responses = [
            self._to_approval_response(
                row,
                applicable=(
                    applicable and row.decision == "approved" and row.plan_version == plan.version
                ),
            )
            for row in approvals
        ]
        return IntegrationPlanResponse(
            id=plan.id,
            workspace_id=plan.workspace_id,
            case_id=plan.case_id,
            version=plan.version,
            gap_matrix_id=plan.gap_matrix_id,
            gap_matrix_version=plan.gap_matrix_version,
            service_spec_id=plan.service_spec_id,
            service_spec_version=plan.service_spec_version,
            capability_map_id=plan.capability_map_id,
            capability_map_version=plan.capability_map_version,
            gap_input_fingerprint=plan.gap_input_fingerprint,
            service_spec_fingerprint=plan.service_spec_fingerprint,
            doc_bundle_hash=plan.doc_bundle_hash,
            snapshot_hash=plan.snapshot_hash,
            plan_content_hash=content_hash,
            ai_plan_run_id=plan.ai_plan_run_id,
            created_by_job_id=plan.created_by_job_id,
            provider=plan.provider,
            model_name=plan.model_name,
            prompt_template_id=plan.prompt_template_id,
            prompt_template_version=plan.prompt_template_version,
            primary_framework=plan.primary_framework,
            status=plan.status,
            is_current=plan.is_current,
            is_stale=is_stale,
            submitted_by=plan.submitted_by,
            submitted_at=plan.submitted_at,
            submission_correlation_id=plan.submission_correlation_id,
            latest_decision=plan.latest_decision,
            latest_decision_by=plan.latest_decision_by,
            latest_decision_at=plan.latest_decision_at,
            latest_decision_reason=plan.latest_decision_reason,
            approval_applicable_to_current_inputs=applicable,
            plan_json=draft,
            steps=[PlanStepResponse.model_validate(step) for step in steps],
            approvals=approval_responses,
            generated_at=plan.generated_at,
            created_at=plan.created_at,
            updated_at=plan.updated_at,
        )

    @staticmethod
    def _to_approval_response(
        row: PlanApproval,
        *,
        applicable: bool,
    ) -> PlanApprovalResponse:
        return PlanApprovalResponse(
            id=row.id,
            workspace_id=row.workspace_id,
            case_id=row.case_id,
            plan_id=row.plan_id,
            plan_version=row.plan_version,
            plan_content_hash=row.plan_content_hash,
            gap_matrix_id=row.gap_matrix_id,
            gap_matrix_version=row.gap_matrix_version,
            gap_input_fingerprint=row.gap_input_fingerprint,
            service_spec_fingerprint=row.service_spec_fingerprint,
            doc_bundle_hash=row.doc_bundle_hash,
            snapshot_hash=row.snapshot_hash,
            approval_digest=row.approval_digest,
            decision=row.decision,
            decided_by=row.decided_by,
            decision_reason=row.decision_reason,
            step_comments_json=list(row.step_comments_json or []),
            submitted_by=row.submitted_by,
            submitted_at=row.submitted_at,
            submission_correlation_id=row.submission_correlation_id,
            decision_correlation_id=row.decision_correlation_id,
            idempotency_key=row.idempotency_key,
            decided_at=row.decided_at,
            applicable_to_current_inputs=applicable,
        )

    def submit_for_review(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
        version: int,
        actor_id: uuid.UUID,
        endpoint: str,
        note: str | None = None,
        idempotency_key: str | None = None,
    ) -> tuple[int, dict[str, Any], bool]:
        """Submit the current valid IntegrationPlan for human review (`awaiting_approval`)."""
        clean_note = redact_string(note.strip()) if note and note.strip() else None
        if clean_note and _RAW_SECRET_VALUE_RE.search(clean_note):
            raise ValidationDomainError("Submission note contains disallowed credential patterns.")

        request_hash = compute_request_hash(
            method="POST",
            endpoint=endpoint,
            workspace_id=workspace_id,
            payload={"case_id": str(case_id), "version": version, "note": clean_note},
        )
        if idempotency_key is not None:
            replay = self._idempotency.check_existing(
                user_id=actor_id,
                endpoint=endpoint,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                case_id=case_id,
            )
            if replay is not None:
                return replay.status_code, replay.body, True

        case = self._get_case_locked(case_id=case_id, workspace_id=workspace_id)
        if idempotency_key is not None:
            locked_replay = self._idempotency.check_existing(
                user_id=actor_id,
                endpoint=endpoint,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                case_id=case_id,
            )
            if locked_replay is not None:
                return locked_replay.status_code, locked_replay.body, True
        if case.status == WorkflowState.CANCELLED.value:
            raise ConflictError("Cannot submit a plan on a cancelled integration case.")

        plan = self._db.execute(
            select(IntegrationPlan)
            .where(
                IntegrationPlan.case_id == case_id,
                IntegrationPlan.version == version,
            )
            .with_for_update()
        ).scalar_one_or_none()
        if plan is None:
            raise NotFoundError(f"IntegrationPlan version {version} was not found for this case.")

        if not plan.is_current:
            raise ConflictError(
                f"IntegrationPlan v{version} is historical ({plan.status}) "
                "and not the current plan."
            )

        if plan.status in {"stale", "invalid", "superseded", "approved", "rejected"}:
            raise ConflictError(
                f"IntegrationPlan v{version} cannot be submitted from status {plan.status!r}."
            )
        if plan.status == "awaiting_approval":
            raise ConflictError(f"IntegrationPlan v{version} is already awaiting approval.")

        fresh, stale_reason = self.check_plan_freshness(case=case, plan=plan)
        if not fresh:
            resolved_reason = stale_reason or "Upstream artifacts changed since plan generation."
            self._invalidate_stale_on_review_attempt(
                case=case,
                plan=plan,
                actor_id=actor_id,
                reason=resolved_reason,
                failure_stage="submit",
            )
            raise ConflictError(f"Cannot submit IntegrationPlan v{version}: {resolved_reason}")

        is_resubmit = plan.status == "changes_requested"
        if plan.status not in {"ready_for_review", "changes_requested"}:
            raise ConflictError(
                f"IntegrationPlan v{version} cannot be submitted from status {plan.status!r}."
            )

        corr_id = correlation_id_var.get() or None
        plan.status = "awaiting_approval"
        plan.submitted_by = actor_id
        plan.submitted_at = datetime.now(UTC)
        plan.submission_correlation_id = corr_id

        if case.status in {
            WorkflowState.PLAN_READY.value,
            WorkflowState.NEEDS_CLARIFICATION.value,
        }:
            prev_status = case.status
            prev_stage = case.current_stage
            next_stage = validate_transition(
                current_state=WorkflowState(prev_status),
                target_state=WorkflowState.AWAITING_APPROVAL,
            )
            case.status = WorkflowState.AWAITING_APPROVAL.value
            case.current_stage = next_stage
            self._audit.record_event(
                actor_type="user",
                actor_id=actor_id,
                case_id=case.id,
                event_type="case.state_transitioned",
                resource_type="integration_case",
                resource_id=case.id,
                details={
                    "from_status": prev_status,
                    "to_status": case.status,
                    "from_stage": prev_stage,
                    "to_stage": next_stage,
                    "reason": (
                        f"IntegrationPlan v{version} "
                        f"{'resubmitted' if is_resubmit else 'submitted'} for approval"
                    ),
                },
            )

        self._audit.record_event(
            actor_type="user",
            actor_id=actor_id,
            case_id=case.id,
            event_type="plan.resubmitted" if is_resubmit else "plan.submitted",
            resource_type="integration_plan",
            resource_id=plan.id,
            details={
                "version": plan.version,
                "gap_matrix_version": plan.gap_matrix_version,
                "gap_input_fingerprint": plan.gap_input_fingerprint,
                "resubmission": is_resubmit,
                "note_present": clean_note is not None,
            },
        )
        self._db.flush()

        steps = list(
            self._db.execute(
                select(PlanStep)
                .where(PlanStep.plan_id == plan.id)
                .order_by(PlanStep.step_order.asc())
            ).scalars()
        )
        approvals = list(
            self._db.execute(
                select(PlanApproval)
                .where(PlanApproval.plan_id == plan.id)
                .order_by(PlanApproval.decided_at.asc())
            ).scalars()
        )
        response_model = self.build_plan_response(
            case=case, plan=plan, steps=steps, approvals=approvals
        )
        body = response_model.model_dump(mode="json")

        if idempotency_key is not None:
            self._idempotency.stage_record(
                user_id=actor_id,
                endpoint=endpoint,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                response_status=200,
                response_body=body,
            )
            try:
                self._db.commit()
            except IntegrityError:
                self._db.rollback()
                winner = self._idempotency.check_existing(
                    user_id=actor_id,
                    endpoint=endpoint,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    case_id=case_id,
                )
                if winner is not None:
                    return winner.status_code, winner.body, True
                raise
        else:
            self._db.commit()

        return 200, body, False

    def record_decision(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
        version: int,
        actor_id: uuid.UUID,
        decision: PlanDecisionType,
        reason: str | None,
        step_comments: list[PlanStepCommentRequest],
        expected_plan_content_hash: str | None,
        endpoint: str,
        idempotency_key: str | None = None,
    ) -> tuple[int, dict[str, Any], bool]:
        """Verify freshness/fingerprints under lock and record immutable PlanApproval."""
        clean_reason = redact_string(reason.strip()) if reason and reason.strip() else None
        if decision in {"rejected", "changes_requested"} and not clean_reason:
            raise ValidationDomainError(
                f"A non-empty reason is mandatory when recording '{decision}'."
            )
        if clean_reason and _RAW_SECRET_VALUE_RE.search(clean_reason):
            raise ValidationDomainError("Decision reason contains disallowed credential patterns.")

        normalized_comments: list[dict[str, str]] = []
        for item in step_comments:
            clean_comment = redact_string(item.comment.strip())
            if _RAW_SECRET_VALUE_RE.search(clean_comment):
                raise ValidationDomainError("Step comment contains disallowed credential patterns.")
            normalized_comments.append({"step_id": item.step_id.strip(), "comment": clean_comment})

        request_hash = compute_request_hash(
            method="POST",
            endpoint=endpoint,
            workspace_id=workspace_id,
            payload={
                "case_id": str(case_id),
                "version": version,
                "decision": decision,
                "reason": clean_reason,
                "step_comments": normalized_comments,
                "expected_plan_content_hash": expected_plan_content_hash,
            },
        )
        if idempotency_key is not None:
            replay = self._idempotency.check_existing(
                user_id=actor_id,
                endpoint=endpoint,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                case_id=case_id,
            )
            if replay is not None:
                return replay.status_code, replay.body, True

        case = self._get_case_locked(case_id=case_id, workspace_id=workspace_id)
        if idempotency_key is not None:
            locked_replay = self._idempotency.check_existing(
                user_id=actor_id,
                endpoint=endpoint,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                case_id=case_id,
            )
            if locked_replay is not None:
                return locked_replay.status_code, locked_replay.body, True
        if case.status == WorkflowState.CANCELLED.value:
            raise ConflictError("Cannot record a plan decision on a cancelled integration case.")

        plan = self._db.execute(
            select(IntegrationPlan)
            .where(
                IntegrationPlan.case_id == case_id,
                IntegrationPlan.version == version,
            )
            .with_for_update()
        ).scalar_one_or_none()
        if plan is None:
            raise NotFoundError(f"IntegrationPlan version {version} was not found for this case.")

        if plan.status in {"stale", "invalid"}:
            self._audit.record_standalone_event(
                actor_type="user",
                actor_id=actor_id,
                case_id=case.id,
                event_type="plan.approval_failed",
                resource_type="integration_plan",
                resource_id=plan.id,
                details={
                    "version": plan.version,
                    "attempted_decision": decision,
                    "reason": f"Plan is already {plan.status}.",
                },
            )
            raise ConflictError(
                f"IntegrationPlan v{version} is {plan.status} and cannot be decided."
            )

        if plan.status in {"approved", "rejected", "superseded"} or not plan.is_current:
            self._audit.record_standalone_event(
                actor_type="user",
                actor_id=actor_id,
                case_id=case.id,
                event_type="plan.approval_failed",
                resource_type="integration_plan",
                resource_id=plan.id,
                details={
                    "version": plan.version,
                    "attempted_decision": decision,
                    "current_status": plan.status,
                    "is_current": plan.is_current,
                    "reason": "Plan version is not in an active reviewable state.",
                },
            )
            raise ConflictError(
                f"IntegrationPlan v{version} (status={plan.status!r}, current={plan.is_current}) "
                "cannot receive a new decision."
            )

        if plan.status != "awaiting_approval":
            self._audit.record_standalone_event(
                actor_type="user",
                actor_id=actor_id,
                case_id=case.id,
                event_type="plan.approval_failed",
                resource_type="integration_plan",
                resource_id=plan.id,
                details={
                    "version": plan.version,
                    "attempted_decision": decision,
                    "current_status": plan.status,
                    "reason": "Plan must be submitted (awaiting_approval) before a decision.",
                },
            )
            raise ConflictError(
                f"IntegrationPlan v{version} must be submitted (status='awaiting_approval') "
                f"before recording a decision (current status: {plan.status!r})."
            )

        # Validate per-step comments target steps that actually belong to this plan
        if normalized_comments:
            valid_step_ids = set(
                self._db.execute(
                    select(PlanStep.step_id).where(PlanStep.plan_id == plan.id)
                ).scalars()
            )
            for c in normalized_comments:
                if c["step_id"] not in valid_step_ids:
                    raise ValidationDomainError(
                        f"Referenced step_id {c['step_id']!r} does not exist in plan v{version}."
                    )

        fresh, stale_reason = self.check_plan_freshness(case=case, plan=plan)
        if not fresh:
            resolved_reason = stale_reason or "Upstream artifacts changed since plan generation."
            self._invalidate_stale_on_review_attempt(
                case=case,
                plan=plan,
                actor_id=actor_id,
                reason=resolved_reason,
                failure_stage="decision",
            )
            raise ConflictError(
                f"Approval blocked because inputs changed concurrently: {resolved_reason}"
            )

        plan_content_hash = compute_plan_content_hash(plan.plan_json)
        ai_review = plan.plan_json.get("ai_review")
        if (
            decision == "approved"
            and ai_review is not None
            and (
                not isinstance(ai_review, dict)
                or ai_review.get("status") != "passed"
                or ai_review.get("blocking_findings") != 0
            )
        ):
            raise ConflictError("Resolve blocking AI review findings before approving this plan.")
        if (
            expected_plan_content_hash is not None
            and expected_plan_content_hash.strip().lower() != plan_content_hash
        ):
            raise ConflictError(
                "Submitted expected_plan_content_hash does not match the stored plan contents."
            )

        digest = compute_approval_digest(
            case_id=case.id,
            workspace_id=case.workspace_id,
            plan_id=plan.id,
            plan_version=plan.version,
            plan_content_hash=plan_content_hash,
            gap_matrix_id=plan.gap_matrix_id,
            gap_matrix_version=plan.gap_matrix_version,
            gap_input_fingerprint=plan.gap_input_fingerprint,
            service_spec_version=plan.service_spec_version,
            service_spec_fingerprint=plan.service_spec_fingerprint,
            doc_bundle_hash=plan.doc_bundle_hash,
            capability_map_version=plan.capability_map_version,
            snapshot_hash=plan.snapshot_hash,
        )
        now = datetime.now(UTC)
        decision_corr_id = correlation_id_var.get() or None

        approval_row = PlanApproval(
            workspace_id=case.workspace_id,
            case_id=case.id,
            plan_id=plan.id,
            plan_version=plan.version,
            plan_content_hash=plan_content_hash,
            gap_matrix_id=plan.gap_matrix_id,
            gap_matrix_version=plan.gap_matrix_version,
            gap_input_fingerprint=plan.gap_input_fingerprint,
            service_spec_fingerprint=plan.service_spec_fingerprint,
            doc_bundle_hash=plan.doc_bundle_hash,
            snapshot_hash=plan.snapshot_hash,
            approval_digest=digest,
            decision=decision,
            decided_by=actor_id,
            decision_reason=clean_reason,
            step_comments_json=normalized_comments,
            submitted_by=plan.submitted_by,
            submitted_at=plan.submitted_at,
            submission_correlation_id=plan.submission_correlation_id,
            decision_correlation_id=decision_corr_id,
            idempotency_key=idempotency_key,
            decided_at=now,
        )
        self._db.add(approval_row)
        self._db.flush()

        plan.latest_decision = decision
        plan.latest_decision_by = actor_id
        plan.latest_decision_at = now
        plan.latest_decision_reason = clean_reason

        target_case_state = (
            WorkflowState.APPROVED if decision == "approved" else WorkflowState.NEEDS_CLARIFICATION
        )
        if decision == "approved":
            plan.status = "approved"
            plan.is_current = True
            case.active_plan_version = plan.version
            decision_event = "plan.approved"
        elif decision == "changes_requested":
            plan.status = "changes_requested"
            plan.is_current = True
            decision_event = "plan.changes_requested"
        else:
            plan.status = "rejected"
            plan.is_current = False
            case.active_plan_version = None
            decision_event = "plan.rejected"

        if case.status == WorkflowState.AWAITING_APPROVAL.value:
            prev_status = case.status
            prev_stage = case.current_stage
            next_stage = validate_transition(
                current_state=WorkflowState(prev_status),
                target_state=target_case_state,
            )
            case.status = target_case_state.value
            case.current_stage = next_stage
            self._audit.record_event(
                actor_type="user",
                actor_id=actor_id,
                case_id=case.id,
                event_type="case.state_transitioned",
                resource_type="integration_case",
                resource_id=case.id,
                details={
                    "from_status": prev_status,
                    "to_status": case.status,
                    "from_stage": prev_stage,
                    "to_stage": next_stage,
                    "reason": f"IntegrationPlan v{version} human review decision: {decision}",
                },
            )

        self._audit.record_event(
            actor_type="user",
            actor_id=actor_id,
            case_id=case.id,
            event_type=decision_event,
            resource_type="plan_approval",
            resource_id=approval_row.id,
            details={
                "plan_id": str(plan.id),
                "plan_version": plan.version,
                "decision": decision,
                "approval_digest": digest,
                "plan_content_hash": plan_content_hash,
                "gap_matrix_version": plan.gap_matrix_version,
                "gap_input_fingerprint": plan.gap_input_fingerprint,
                "has_reason": clean_reason is not None,
                "step_comments_count": len(normalized_comments),
            },
        )
        self._db.flush()

        resp_model = self._to_approval_response(
            approval_row,
            applicable=(decision == "approved"),
        )
        body = resp_model.model_dump(mode="json")

        if idempotency_key is not None:
            self._idempotency.stage_record(
                user_id=actor_id,
                endpoint=endpoint,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                response_status=201,
                response_body=body,
            )
            try:
                self._db.commit()
            except IntegrityError:
                self._db.rollback()
                winner = self._idempotency.check_existing(
                    user_id=actor_id,
                    endpoint=endpoint,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    case_id=case_id,
                )
                if winner is not None:
                    return winner.status_code, winner.body, True
                raise
        else:
            self._db.commit()

        return 201, body, False

    def list_decisions(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
        version: int,
    ) -> tuple[IntegrationCase, IntegrationPlan, list[PlanApproval]]:
        """Return immutable decision history for a specific IntegrationPlan version."""
        case = self._db.execute(
            select(IntegrationCase).where(
                IntegrationCase.id == case_id,
                IntegrationCase.workspace_id == workspace_id,
            )
        ).scalar_one_or_none()
        if case is None:
            raise NotFoundError(f"Integration case '{case_id}' was not found.")

        plan = self._db.execute(
            select(IntegrationPlan).where(
                IntegrationPlan.case_id == case_id,
                IntegrationPlan.version == version,
            )
        ).scalar_one_or_none()
        if plan is None:
            raise NotFoundError(f"IntegrationPlan version {version} was not found for this case.")

        approvals = list(
            self._db.execute(
                select(PlanApproval)
                .where(PlanApproval.plan_id == plan.id)
                .order_by(PlanApproval.decided_at.asc())
            ).scalars()
        )
        return case, plan, approvals
