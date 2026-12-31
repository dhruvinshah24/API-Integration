"""Publish delivery artifacts and persist a single explicit human review decision."""

from datetime import timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import ConflictError, NotFoundError, ValidationDomainError
from app.core.logging import redact_string
from app.db.models import (
    CapabilityMapRecord,
    ExecutionDecision,
    ExecutionDelivery,
    ExecutionRun,
    GapMatrixRecord,
    ServiceSpecification,
)
from app.schemas.ai import IntegrationPlanDraft
from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import ServiceSpec
from app.schemas.execution_delivery import ExecutionCloseoutRequest, ExecutionDecisionRequest
from app.schemas.planning import GapMatrix
from app.services.audit.service import AuditService
from app.services.execution import ExecutionService, PreflightError
from app.services.execution_artifacts import ARTIFACTS, assemble_delivery, capture_closeout_evidence
from app.services.execution_steps import open_run_git
from app.services.execution_verification import VerificationInputs
from app.services.planning.service import compute_service_spec_fingerprint
from app.services.workflow.readiness import transition_case_in_transaction
from app.services.workflow.state_machine import WorkflowState


def _review_key(key: str, reason: str | None) -> str:
    key = key.strip()
    if not key:
        raise ValidationDomainError("Idempotency-Key must not be blank.")
    if reason is not None and redact_string(reason) != reason:
        raise ValidationDomainError("Decision reason contains recognizable sensitive content.")
    return key


class ExecutionReviewService:
    def __init__(
        self, db: Session, settings: Settings, workspace_id: UUID, case_id: UUID, run_id: UUID
    ) -> None:
        self.db = db
        self.settings = settings
        self.workspace_id = workspace_id
        self.case_id = case_id
        self.run_id = run_id
        self.execution = ExecutionService(db, settings)

    def prepare(self, actor_id: UUID) -> ExecutionDelivery:
        self.execution.lock_review_case(self.workspace_id, self.case_id, actor_id)
        run = self.execution.get(self.workspace_id, self.case_id, self.run_id)
        saved = self.db.get(ExecutionDelivery, run.id)
        if saved is not None and run.status in {"accepted", "rejected", "closed"}:
            return saved
        inputs = self.execution.lock_initialized_inputs(
            self.workspace_id, self.case_id, run.id, actor_id
        )
        git, baseline, head = open_run_git(self.settings, self.workspace_id, run.id, inputs)
        if saved is not None:
            if (saved.baseline_commit, saved.head_commit) != (baseline, head):
                raise ConflictError("The execution no longer matches its saved delivery.")
            return saved

        draft = IntegrationPlanDraft.model_validate(inputs.plan.plan_json)
        plan = inputs.plan
        original = self.db.get(GapMatrixRecord, plan.gap_matrix_id)
        specification = self.db.get(ServiceSpecification, plan.service_spec_id)
        capability = self.db.get(CapabilityMapRecord, plan.capability_map_id)
        if (
            original is None
            or specification is None
            or capability is None
            or any(row.case_id != run.case_id for row in (original, specification, capability))
            or original.input_fingerprint != plan.gap_input_fingerprint
            or original.service_spec_id != plan.service_spec_id
            or original.capability_map_id != plan.capability_map_id
            or compute_service_spec_fingerprint(specification) != plan.service_spec_fingerprint
            or capability.snapshot_hash != plan.snapshot_hash
        ):
            raise ConflictError("The pinned inputs for post-execution verification do not match.")
        verification = VerificationInputs(
            spec=ServiceSpec.model_validate(specification.spec_json),
            original=GapMatrix.model_validate(original.matrix_json),
            original_capability=CapabilityMap.model_validate(capability.map_json),
            spec_fingerprint=plan.service_spec_fingerprint,
        )
        delivery = assemble_delivery(
            run,
            draft,
            git,
            baseline,
            head,
            settings=self.settings,
            verification=verification,
        )
        self.db.add(delivery)
        AuditService(self.db).record_event(
            case_id=run.case_id,
            actor_type="user",
            actor_id=actor_id,
            event_type="execution.ready_for_review",
            resource_type="execution_run",
            resource_id=run.id,
            details={"diff_sha256": delivery.diff_sha256, "head_commit": head},
        )
        self.db.commit()
        return delivery

    def delivery(self) -> ExecutionDelivery:
        self.execution.get(self.workspace_id, self.case_id, self.run_id)
        saved = self.db.get(ExecutionDelivery, self.run_id)
        if saved is None:
            raise NotFoundError("Execution delivery has not been prepared.")
        return saved

    def artifact(self, name: str) -> tuple[bytes, str, str]:
        saved = self.delivery()
        if name not in ARTIFACTS:
            raise NotFoundError("Delivery artifact was not found.")
        column, media_type = ARTIFACTS[name]
        return getattr(saved, column), media_type, saved.artifacts[name]["sha256"]

    def decision(self) -> ExecutionDecision:
        self.execution.get(self.workspace_id, self.case_id, self.run_id)
        saved = self.db.get(ExecutionDecision, self.run_id)
        if saved is None:
            raise NotFoundError("Execution decision has not been recorded.")
        return saved

    def decide(
        self, actor_id: UUID, key: str, request: ExecutionDecisionRequest
    ) -> tuple[ExecutionDecision, bool]:
        key = _review_key(key, request.reason)
        if request.decision == "rejected" and request.reason is None:
            raise ValidationDomainError("A rejection requires a reason.")
        case, role = self.execution.lock_review_case(self.workspace_id, self.case_id, actor_id)
        run = self.execution.get(self.workspace_id, self.case_id, self.run_id)
        fields = request.model_dump()
        existing = self._replay(run.id, actor_id, key, fields)
        if existing is not None:
            return existing, True

        delivery = self.delivery()
        if (
            request.execution_binding_digest != run.execution_binding_digest
            or request.execution_binding_digest != delivery.execution_binding_digest
            or request.expected_diff_sha256 != delivery.diff_sha256
        ):
            raise ConflictError(
                "Review the current execution binding and final diff before deciding."
            )
        inputs = self.execution.lock_initialized_inputs(
            self.workspace_id, self.case_id, run.id, actor_id
        )
        _, baseline, head = open_run_git(self.settings, self.workspace_id, run.id, inputs)
        if (delivery.baseline_commit, delivery.head_commit) != (baseline, head):
            raise ConflictError("The execution no longer matches the reviewed Git commits.")

        decision = ExecutionDecision(
            run_id=run.id,
            actor_id=actor_id,
            actor_role=role,
            idempotency_key=key,
            **fields,
        )
        self._record_terminal(
            run, decision, {"diff_sha256": delivery.diff_sha256, "head_commit": head}
        )
        if request.decision == "accepted":
            for state in (WorkflowState.EXECUTING, WorkflowState.COMPLETED):
                transition_case_in_transaction(
                    self.db,
                    case=case,
                    target_state=state,
                    actor_type="user",
                    actor_id=actor_id,
                    reason="execution_delivery_accepted",
                )
        self.db.commit()
        return decision, False

    def closeout(
        self, actor_id: UUID, key: str, request: ExecutionCloseoutRequest
    ) -> tuple[ExecutionDecision, bool]:
        key = _review_key(key, request.reason)
        _, role = self.execution.lock_review_case(self.workspace_id, self.case_id, actor_id)
        run = self.execution.get(self.workspace_id, self.case_id, self.run_id)
        fields = {**request.model_dump(), "decision": "closed"}
        existing = self._replay(run.id, actor_id, key, fields)
        if existing is not None:
            return existing, True
        if (
            run.status != "initialized"
            or request.execution_binding_digest != run.execution_binding_digest
        ):
            raise ConflictError("Closeout requires the binding of an initialized execution.")
        blocker_code = None
        try:
            self.execution.lock_initialized_inputs(
                self.workspace_id, self.case_id, run.id, actor_id
            )
        except PreflightError as exc:
            blocker_code = exc.error_code
        evidence = capture_closeout_evidence(self.settings, run, blocker_code)
        decision = ExecutionDecision(
            run_id=run.id,
            actor_id=actor_id,
            actor_role=role,
            idempotency_key=key,
            closeout_evidence=evidence.model_dump(mode="json"),
            **fields,
        )
        self._record_terminal(run, decision, {"blocker_code": evidence.blocker_code})
        self.db.commit()
        return decision, False

    def _replay(
        self, run_id: UUID, actor_id: UUID, key: str, fields: dict[str, object]
    ) -> ExecutionDecision | None:
        existing = self.db.get(ExecutionDecision, run_id)
        if existing is not None and (
            existing.actor_id != actor_id
            or existing.idempotency_key != key
            or any(getattr(existing, field) != value for field, value in fields.items())
        ):
            raise ConflictError("This execution already has an immutable decision.")
        return existing

    def _record_terminal(
        self, run: ExecutionRun, decision: ExecutionDecision, details: dict[str, str]
    ) -> None:
        self.db.add(decision)
        run.status = decision.decision
        run.retention_until = self.db.execute(select(func.now())).scalar_one() + timedelta(
            seconds=self.settings.execution_workspace_retention_seconds
        )
        AuditService(self.db).record_event(
            case_id=run.case_id,
            actor_type="user",
            actor_id=decision.actor_id,
            event_type=f"execution.{decision.decision}",
            resource_type="execution_run",
            resource_id=run.id,
            details=details,
        )
