"""Bind an explicit execution authorization to immutable approved inputs."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import (
    ConflictError,
    DomainError,
    ForbiddenError,
    NotFoundError,
    ValidationDomainError,
)
from app.db.models import (
    CapabilityMapRecord,
    ExecutionRun,
    IntegrationCase,
    IntegrationPlan,
    PlanApproval,
    RepositorySource,
    WorkspaceMember,
)
from app.schemas.ai import IntegrationPlanDraft
from app.services.audit.service import AuditService
from app.services.execution_patch import validate_supporting_test_path
from app.services.execution_workspace import (
    execution_parent,
    initialize_workspace,
    inspect_execution_archive,
)
from app.services.planning.requirement_extractor import canonical_sha256
from app.services.policy.approval_service import (
    PlanApprovalService,
    compute_approval_digest,
    compute_plan_content_hash,
)
from app.services.storage.service import StorageService

_ACTIVE = ("initializing", "initialized")


class PreflightError(ConflictError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = code


class ExecutionCommitUnconfirmedError(DomainError):
    status_code = 503
    error_code = "execution_commit_unconfirmed"


@dataclass(frozen=True)
class ApprovedInput:
    plan: IntegrationPlan
    approval: PlanApproval
    repository: RepositorySource
    archive: bytes
    paths: list[str]

    def binding_digest(self) -> str:
        return canonical_sha256(
            {
                "version": "5.1",
                "approval_id": str(self.approval.id),
                "approval_digest": self.approval.approval_digest,
                "repository_source_id": str(self.repository.id),
                "snapshot_hash": self.plan.snapshot_hash,
            }
        )


def check_expected_approval(actual: str, expected: str | None) -> None:
    if expected is not None and actual != expected:
        raise PreflightError(
            "execution_approval_changed", "The approval changed. Review the current plan again."
        )


def finish_initialization(run: ExecutionRun, *, failure_code: str | None = None) -> None:
    if run.status != "initializing":
        raise ConflictError("Only an initializing execution can finish initialization.")
    run.status = "failed" if failure_code else "initialized"
    run.failure_code = failure_code


class ExecutionService:
    def __init__(self, db: Session, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self.audit = AuditService(db)
        self.storage = StorageService(settings.storage_root)

    def _case(
        self, workspace_id: uuid.UUID, case_id: uuid.UUID, *, lock: bool = False
    ) -> IntegrationCase:
        query = select(IntegrationCase).where(
            IntegrationCase.id == case_id, IntegrationCase.workspace_id == workspace_id
        )
        case = self.db.scalar(query.with_for_update() if lock else query)
        if case is None:
            raise NotFoundError("Integration case was not found.")
        return case

    def _preflight(
        self, case: IntegrationCase, version: int, *, active_run_id: uuid.UUID | None = None
    ) -> ApprovedInput:
        plan = self.db.scalar(
            select(IntegrationPlan).where(
                IntegrationPlan.case_id == case.id,
                IntegrationPlan.workspace_id == case.workspace_id,
                IntegrationPlan.version == version,
            )
        )
        if plan is None:
            raise PreflightError("execution_plan_version", "The requested plan version is missing.")
        if plan.status == "stale" or not plan.is_current:
            raise PreflightError("execution_plan_stale", "Regenerate and approve a current plan.")
        if case.active_plan_version != version:
            raise PreflightError("execution_plan_version", "Select the current plan version.")
        if plan.status != "approved" or case.status != "approved":
            raise PreflightError(
                "execution_plan_unapproved", "Approve the plan before authorizing."
            )
        approval = self.db.scalar(
            select(PlanApproval)
            .where(
                PlanApproval.case_id == case.id,
                PlanApproval.workspace_id == case.workspace_id,
                PlanApproval.plan_id == plan.id,
                PlanApproval.plan_version == version,
            )
            .order_by(PlanApproval.decided_at.desc(), PlanApproval.id.desc())
            .limit(1)
        )
        if approval is None or approval.decision != "approved":
            raise PreflightError(
                "execution_plan_unapproved", "The approval ledger has no approval."
            )
        plan_hash = compute_plan_content_hash(plan.plan_json)
        digest = compute_approval_digest(
            case_id=case.id,
            workspace_id=case.workspace_id,
            plan_id=plan.id,
            plan_version=version,
            plan_content_hash=plan_hash,
            gap_matrix_id=plan.gap_matrix_id,
            gap_matrix_version=plan.gap_matrix_version,
            gap_input_fingerprint=plan.gap_input_fingerprint,
            service_spec_version=plan.service_spec_version,
            service_spec_fingerprint=plan.service_spec_fingerprint,
            doc_bundle_hash=plan.doc_bundle_hash,
            capability_map_version=plan.capability_map_version,
            snapshot_hash=plan.snapshot_hash,
        )
        if approval.approval_digest != digest or approval.plan_content_hash != plan_hash:
            raise PreflightError("execution_approval_digest", "The plan differs from its approval.")
        if plan.plan_json.get("plan_review") is not None and not plan.plan_json.get(
            "api_integration_steps"
        ):
            raise PreflightError(
                "execution_no_implementation_scope",
                "This plan has no verified implementation steps. Resolve its investigations first.",
            )
        cap = self.db.get(CapabilityMapRecord, plan.capability_map_id)
        repo = self.db.get(RepositorySource, cap.repository_source_id) if cap else None
        if cap is None or cap.case_id != case.id or repo is None or repo.case_id != case.id:
            raise PreflightError(
                "execution_repository_missing", "The approved repository is missing."
            )
        if (
            not self.storage.is_valid_sha256(plan.snapshot_hash)
            or repo.archive_sha256 != plan.snapshot_hash
            or approval.snapshot_hash != plan.snapshot_hash
        ):
            raise PreflightError(
                "execution_repository_changed", "The repository fingerprint changed."
            )
        fresh, reason = PlanApprovalService(self.db, self.settings).check_plan_freshness(
            case=case, plan=plan
        )
        if not fresh:
            raise PreflightError(
                "execution_plan_stale", reason or "Regenerate and approve the plan."
            )
        current_run_id = self.db.scalar(
            select(ExecutionRun.id).where(
                ExecutionRun.case_id == case.id, ExecutionRun.status.in_(_ACTIVE)
            )
        )
        if current_run_id != active_run_id:
            raise PreflightError("execution_active", "This case already has an active execution.")
        expected = f"workspaces/{case.workspace_id}/repos/{plan.snapshot_hash}.zip"
        if repo.storage_rel_path != expected:
            raise PreflightError(
                "execution_repository_changed", "The repository storage binding changed."
            )
        try:
            target = self.storage.resolve_safe_path(expected)
            if target != self.storage.root / expected:
                raise ValidationDomainError("Invalid repository path.")
            archive = self.storage.read_document_bytes(
                expected, max_bytes=self.settings.max_repo_upload_bytes
            )
        except (OSError, ValidationDomainError) as exc:
            raise PreflightError(
                "execution_repository_missing", "Restore or upload the approved repository archive."
            ) from exc
        if (
            hashlib.sha256(archive).hexdigest() != plan.snapshot_hash
            or len(archive) != repo.byte_size
        ):
            raise PreflightError(
                "execution_repository_changed", "The ZIP differs from the approved input."
            )
        paths = [entry["relative_path"] for entry in repo.files_manifest_json]
        try:
            inspect_execution_archive(self.settings, archive, paths=paths)
        except (ValidationDomainError, NotImplementedError) as exc:
            raise PreflightError(
                "execution_archive_unsafe", "Re-upload and analyze a safe repository snapshot."
            ) from exc
        review = IntegrationPlanDraft.model_validate(plan.plan_json).plan_review
        if review is not None:
            try:
                for step in review.steps:
                    for test in step.supporting_tests:
                        validate_supporting_test_path(test, set(paths))
            except ValidationDomainError as exc:
                raise PreflightError("execution_test_scope_invalid", str(exc)) from exc
        try:
            execution_parent(self.storage, case.workspace_id)
        except (OSError, ValidationDomainError) as exc:
            raise PreflightError(
                "execution_storage_unavailable", "Check the configured execution storage."
            ) from exc
        return ApprovedInput(plan, approval, repo, archive, paths)

    def preflight(
        self,
        workspace_id: uuid.UUID,
        case_id: uuid.UUID,
        version: int,
        *,
        expected_approval_digest: str | None = None,
    ) -> None:
        inputs = self._preflight(self._case(workspace_id, case_id), version)
        check_expected_approval(inputs.approval.approval_digest, expected_approval_digest)

    def _authorizer_role(self, workspace_id: uuid.UUID, actor_id: uuid.UUID) -> str:
        role = self.db.scalar(
            select(WorkspaceMember.role)
            .where(
                WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.user_id == actor_id
            )
            .with_for_update(read=True)
        )
        if role not in ("admin", "developer"):
            raise ForbiddenError("Insufficient workspace role for execution authorization.")
        return role

    def lock_initialized_inputs(
        self, workspace_id: uuid.UUID, case_id: uuid.UUID, run_id: uuid.UUID, actor_id: uuid.UUID
    ) -> ApprovedInput:
        case = self._case(workspace_id, case_id, lock=True)
        self._authorizer_role(workspace_id, actor_id)
        run = self.get(workspace_id, case_id, run_id)
        return self.recheck_initialized_inputs(case, run)

    def recheck_initialized_inputs(self, case: IntegrationCase, run: ExecutionRun) -> ApprovedInput:
        """Recheck an already scoped run without changing it or recording an audit event."""
        if run.status != "initialized":
            raise ConflictError("Only initialized execution runs accept structured patches.")
        inputs = self._preflight(case, run.plan_version, active_run_id=run.id)
        if (
            run.plan_id != inputs.plan.id
            or run.approval_id != inputs.approval.id
            or run.approval_digest != inputs.approval.approval_digest
            or run.repository_source_id != inputs.repository.id
            or run.snapshot_hash != inputs.plan.snapshot_hash
            or run.execution_binding_digest != inputs.binding_digest()
        ):
            raise PreflightError(
                "execution_binding_changed",
                "Execution authorization no longer matches the approved inputs.",
            )
        return inputs

    def lock_review_case(
        self, workspace_id: uuid.UUID, case_id: uuid.UUID, actor_id: uuid.UUID
    ) -> tuple[IntegrationCase, str]:
        case = self._case(workspace_id, case_id, lock=True)
        return case, self._authorizer_role(workspace_id, actor_id)

    def authorize(
        self,
        *,
        workspace_id: uuid.UUID,
        case_id: uuid.UUID,
        actor_id: uuid.UUID,
        version: int,
        key: str,
        expected_approval_digest: str | None = None,
    ) -> tuple[ExecutionRun, bool]:
        case = self._case(workspace_id, case_id, lock=True)
        role = self._authorizer_role(workspace_id, actor_id)
        existing = self.db.scalar(
            select(ExecutionRun).where(
                ExecutionRun.case_id == case_id,
                ExecutionRun.authorized_by == actor_id,
                ExecutionRun.idempotency_key == key,
            )
        )
        if existing is not None:
            check_expected_approval(existing.approval_digest, expected_approval_digest)
            if existing.plan_version != version:
                self.audit.record_standalone_event(
                    event_type="execution.idempotency_conflict",
                    actor_type="user",
                    actor_id=actor_id,
                    case_id=case_id,
                    resource_type="execution_run",
                    resource_id=existing.id,
                    details={"plan_version": version},
                )
                raise PreflightError(
                    "execution_idempotency_conflict",
                    "Use a new Idempotency-Key for a different plan version.",
                )
            return existing, True
        try:
            inputs = self._preflight(case, version)
            check_expected_approval(inputs.approval.approval_digest, expected_approval_digest)
        except PreflightError as exc:
            self.audit.record_standalone_event(
                event_type="execution.preflight_failed",
                actor_type="user",
                actor_id=actor_id,
                case_id=case_id,
                resource_type="integration_case",
                resource_id=case_id,
                details={"plan_version": version, "reason": exc.error_code},
            )
            raise

        run = ExecutionRun(
            id=uuid.uuid4(),
            workspace_id=workspace_id,
            case_id=case_id,
            plan_id=inputs.plan.id,
            plan_version=version,
            approval_id=inputs.approval.id,
            approval_digest=inputs.approval.approval_digest,
            repository_source_id=inputs.repository.id,
            snapshot_hash=inputs.plan.snapshot_hash,
            execution_binding_digest=inputs.binding_digest(),
            authorized_by=actor_id,
            authorized_role=role,
            idempotency_key=key,
            status="initializing",
        )
        self.db.add(run)
        self._record(run, "execution.authorized")
        try:
            with initialize_workspace(
                self.settings,
                workspace_id=workspace_id,
                run_id=run.id,
                raw=inputs.archive,
                paths=inputs.paths,
            ):
                finish_initialization(run)
                self._record(run, "execution.initialized")
        except (OSError, ValidationDomainError):
            finish_initialization(run, failure_code="execution_workspace_initialization_failed")
            self._record(run, "execution.initialization_failed")

        # A disconnect during COMMIT can leave a durable run. Keep its workspace intact.
        try:
            self.db.commit()
        except DBAPIError as exc:
            if not exc.connection_invalidated:
                raise
            raise ExecutionCommitUnconfirmedError(
                "The execution commit could not be confirmed. Retry with the same Idempotency-Key."
            ) from exc
        return run, False

    def _record(self, run: ExecutionRun, event_type: str) -> None:
        self.audit.record_event(
            actor_type="user",
            actor_id=run.authorized_by,
            case_id=run.case_id,
            event_type=event_type,
            resource_type="execution_run",
            resource_id=run.id,
            details={"plan_version": run.plan_version, "status": run.status},
        )

    def list_runs(self, workspace_id: uuid.UUID, case_id: uuid.UUID) -> list[ExecutionRun]:
        self._case(workspace_id, case_id)
        return list(
            self.db.scalars(
                select(ExecutionRun)
                .where(ExecutionRun.workspace_id == workspace_id, ExecutionRun.case_id == case_id)
                .order_by(
                    ExecutionRun.status.in_(_ACTIVE).desc(),
                    ExecutionRun.created_at.desc(),
                    ExecutionRun.id.desc(),
                )
                .limit(25)
            )
        )

    def get(
        self,
        workspace_id: uuid.UUID,
        case_id: uuid.UUID,
        run_id: uuid.UUID,
        *,
        lock_for_read: bool = False,
    ) -> ExecutionRun:
        query = select(ExecutionRun).where(
            ExecutionRun.workspace_id == workspace_id,
            ExecutionRun.case_id == case_id,
            ExecutionRun.id == run_id,
        )
        run = self.db.scalar(query.with_for_update(read=True) if lock_for_read else query)
        if run is None:
            raise NotFoundError("Execution run was not found.")
        return run
