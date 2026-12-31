"""Planning service for GapMatrix analysis and versioned IntegrationPlan orchestration."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import ConflictError, NotFoundError, ValidationDomainError
from app.core.logging import redact_string
from app.db.models.case import IntegrationCase
from app.db.models.documentation import DocumentationSource, ServiceSpecification
from app.db.models.planning import (
    GapMatrixRecord,
    IntegrationPlan,
    PlanApproval,
    PlanStep,
)
from app.db.models.repository import CapabilityMapRecord, RepositorySource
from app.schemas.ai import PlanDeferralRequest, SupportingTestScope
from app.schemas.job import JobCreateRequest, JobType
from app.schemas.planning import GapMatrix, PlanStatus
from app.services.execution_patch import validate_supporting_test_path
from app.services.jobs.service import JobService
from app.services.planning.requirement_extractor import canonical_sha256
from app.services.workflow.state_machine import WorkflowState


def compute_service_spec_fingerprint(spec_record: ServiceSpecification) -> str:
    """Compute canonical SHA-256 fingerprint binding ServiceSpec version and contents."""
    return canonical_sha256(
        {
            "service_spec_id": str(spec_record.id),
            "version": spec_record.version,
            "doc_bundle_hash": spec_record.doc_bundle_hash,
            "spec_json": spec_record.spec_json,
        }
    )


class PlanningService:
    """Coordinate workspace-scoped gap-analysis and IntegrationPlan jobs and reads."""

    def __init__(self, db: Session, settings: Settings) -> None:
        self._db = db
        self._settings = settings

    def get_case_in_workspace(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
    ) -> IntegrationCase:
        case = self._db.execute(
            select(IntegrationCase).where(
                IntegrationCase.id == case_id,
                IntegrationCase.workspace_id == workspace_id,
            )
        ).scalar_one_or_none()
        if case is None:
            raise NotFoundError(f"Integration case '{case_id}' was not found.")
        return case

    def validate_gap_analysis_inputs(
        self,
        *,
        case: IntegrationCase,
    ) -> tuple[ServiceSpecification, CapabilityMapRecord]:
        """Verify ServiceSpec & CapabilityMap exist and match active hashes."""
        if case.status == WorkflowState.CANCELLED.value:
            raise ConflictError("Cannot run gap analysis on a cancelled integration case.")

        latest_spec = self._db.execute(
            select(ServiceSpecification)
            .where(ServiceSpecification.case_id == case.id)
            .order_by(ServiceSpecification.version.desc())
            .limit(1)
        ).scalar_one_or_none()
        if latest_spec is None:
            raise ValidationDomainError(
                "Generate a ServiceSpecification before running deterministic gap analysis."
            )

        latest_cap = self._db.execute(
            select(CapabilityMapRecord)
            .where(CapabilityMapRecord.case_id == case.id)
            .order_by(CapabilityMapRecord.version.desc())
            .limit(1)
        ).scalar_one_or_none()
        if latest_cap is None:
            raise ValidationDomainError(
                "Generate a PHP CapabilityMap before running deterministic gap analysis."
            )

        unanalysed_docs = (
            self._db.execute(
                select(DocumentationSource.id).where(
                    DocumentationSource.case_id == case.id,
                    DocumentationSource.parse_status == "uploaded",
                )
            ).first()
            is not None
        )
        if unanalysed_docs or (
            case.active_doc_hash is not None and latest_spec.doc_bundle_hash != case.active_doc_hash
        ):
            raise ValidationDomainError(
                "Documentation sources have changed since the latest ServiceSpec; "
                "re-run documentation analysis first."
            )

        repo_row = self._db.get(RepositorySource, latest_cap.repository_source_id)
        if repo_row is None or repo_row.analysis_status != "analysed":
            raise ValidationDomainError(
                "Latest CapabilityMap's repository snapshot is not analysed."
            )
        if (
            case.active_commit_sha is not None
            and latest_cap.snapshot_hash != case.active_commit_sha
        ):
            raise ValidationDomainError(
                "Repository snapshot changed since the latest CapabilityMap; "
                "re-run PHP repository analysis first."
            )

        return latest_spec, latest_cap

    def validate_plan_generation_inputs(
        self,
        *,
        case: IntegrationCase,
    ) -> tuple[GapMatrixRecord, ServiceSpecification, CapabilityMapRecord]:
        """Verify latest current valid GapMatrix matches active ServiceSpec and CapabilityMap."""
        if case.status == WorkflowState.CANCELLED.value:
            raise ConflictError("Cannot generate a plan on a cancelled integration case.")

        latest_spec, latest_cap = self.validate_gap_analysis_inputs(case=case)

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
            has_stale = (
                self._db.execute(
                    select(GapMatrixRecord.id).where(
                        GapMatrixRecord.case_id == case.id,
                        GapMatrixRecord.analysis_status == "stale",
                    )
                ).first()
                is not None
            )
            if has_stale:
                raise ValidationDomainError(
                    "Latest GapMatrix became stale after source updates; "
                    "re-run deterministic gap analysis before generating an IntegrationPlan."
                )
            raise ValidationDomainError(
                "Run deterministic gap analysis before generating an IntegrationPlan."
            )

        if (
            current_gap.service_spec_id != latest_spec.id
            or current_gap.service_spec_version != latest_spec.version
            or current_gap.doc_bundle_hash != latest_spec.doc_bundle_hash
            or current_gap.capability_map_id != latest_cap.id
            or current_gap.capability_map_version != latest_cap.version
            or current_gap.snapshot_hash != latest_cap.snapshot_hash
        ):
            raise ValidationDomainError(
                "Current GapMatrix is out of sync with the latest ServiceSpecification or "
                "CapabilityMap; re-run deterministic gap analysis first."
            )

        return current_gap, latest_spec, latest_cap

    def enqueue_gap_analysis(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
        actor_id: uuid.UUID,
        endpoint: str,
        idempotency_key: str,
        max_attempts: int = 3,
    ) -> tuple[int, dict[str, Any], bool]:
        """Validate prerequisites and enqueue an idempotent `analyse_gaps` job."""
        case = self.get_case_in_workspace(case_id=case_id, workspace_id=workspace_id)
        latest_spec, latest_cap = self.validate_gap_analysis_inputs(case=case)

        return JobService(self._db).create_job_idempotent(
            case_id=case_id,
            workspace_id=workspace_id,
            actor_id=actor_id,
            endpoint=endpoint,
            idempotency_key=idempotency_key,
            payload=JobCreateRequest(
                job_type=JobType.ANALYSE_GAPS,
                payload_json={
                    "service_spec_version": latest_spec.version,
                    "doc_bundle_hash": latest_spec.doc_bundle_hash,
                    "capability_map_version": latest_cap.version,
                    "snapshot_hash": latest_cap.snapshot_hash,
                    "engine_version": self._settings.gap_engine_version,
                    "rules_version": self._settings.gap_rules_version,
                },
                max_attempts=max_attempts,
            ),
        )

    def enqueue_plan_generation(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
        actor_id: uuid.UUID,
        endpoint: str,
        idempotency_key: str,
        max_attempts: int = 3,
        prompt_template_version: str | None = None,
        human_deferrals: tuple[PlanDeferralRequest, ...] = (),
        implementation_targets: tuple[str, ...] = (),
        supporting_tests: tuple[SupportingTestScope, ...] = (),
        expected_gap_input_fingerprint: str | None = None,
    ) -> tuple[int, dict[str, Any], bool]:
        """Validate GapMatrix/inputs and enqueue an idempotent `generate_plan` job."""
        case = self.get_case_in_workspace(case_id=case_id, workspace_id=workspace_id)
        current_gap, latest_spec, latest_cap = self.validate_plan_generation_inputs(case=case)

        payload_data: dict[str, Any] = {
            "gap_matrix_id": str(current_gap.id),
            "gap_matrix_version": current_gap.version,
            "gap_input_fingerprint": current_gap.input_fingerprint,
            "service_spec_version": latest_spec.version,
            "doc_bundle_hash": latest_spec.doc_bundle_hash,
            "capability_map_version": latest_cap.version,
            "snapshot_hash": latest_cap.snapshot_hash,
        }
        if prompt_template_version:
            payload_data["prompt_template_version"] = prompt_template_version

        if (expected_gap_input_fingerprint is not None
                and expected_gap_input_fingerprint != current_gap.input_fingerprint):
            raise ConflictError("Gap Analysis changed. Review the current result before planning.")

        if implementation_targets or supporting_tests:
            if expected_gap_input_fingerprint != current_gap.input_fingerprint:
                raise ConflictError("Review the current GapMatrix before requesting scoped work.")
            targets = set(implementation_targets)
            actionable = {
                item.requirement_id
                for item in GapMatrix.model_validate(current_gap.matrix_json).items
                if item.actionable
            }
            if (
                len(targets) != len(implementation_targets)
                or not targets <= actionable
                or targets & {entry.requirement_id for entry in human_deferrals}
                or not {entry.requirement_id for entry in supporting_tests} <= targets
            ):
                raise ValidationDomainError(
                    "Invalid implementation targets or supporting test associations."
                )
            if supporting_tests:
                repo = self._db.get(RepositorySource, latest_cap.repository_source_id)
                if repo is None or repo.case_id != case.id:
                    raise ConflictError("Pinned repository snapshot is unavailable.")
                paths = {entry["relative_path"] for entry in repo.files_manifest_json}
                for test in supporting_tests:
                    validate_supporting_test_path(test, paths)
            payload_data["implementation_targets"] = list(implementation_targets)
            payload_data["supporting_tests"] = [
                entry.model_dump(mode="json") for entry in supporting_tests
            ]

        if human_deferrals:
            if expected_gap_input_fingerprint != current_gap.input_fingerprint:
                raise ConflictError(
                    "Review the current GapMatrix before recording human deferrals."
                )
            ids = {entry.requirement_id for entry in human_deferrals}
            actionable = {
                item.requirement_id
                for item in GapMatrix.model_validate(current_gap.matrix_json).items
                if item.actionable
            }
            if len(ids) != len(human_deferrals) or not ids <= actionable:
                raise ValidationDomainError(
                    "Deferrals must uniquely identify current actionable gaps."
                )
            payload_data["human_deferrals"] = [
                {"requirement_id": entry.requirement_id, "reason": redact_string(entry.reason)}
                for entry in human_deferrals
            ]

        return JobService(self._db).create_job_idempotent(
            case_id=case_id,
            workspace_id=workspace_id,
            actor_id=actor_id,
            endpoint=endpoint,
            idempotency_key=idempotency_key,
            payload=JobCreateRequest(
                job_type=JobType.GENERATE_PLAN,
                payload_json=payload_data,
                max_attempts=max_attempts,
            ),
        )

    def get_gap_matrix(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
        version: int | None = None,
    ) -> tuple[GapMatrixRecord, GapMatrix]:
        """Fetch latest current valid GapMatrixRecord or explicit historical version."""
        self.get_case_in_workspace(case_id=case_id, workspace_id=workspace_id)
        if version is not None:
            record = self._db.execute(
                select(GapMatrixRecord).where(
                    GapMatrixRecord.case_id == case_id,
                    GapMatrixRecord.version == version,
                )
            ).scalar_one_or_none()
            if record is None:
                raise NotFoundError(f"GapMatrix version {version} was not found for this case.")
        else:
            record = self._db.execute(
                select(GapMatrixRecord)
                .where(
                    GapMatrixRecord.case_id == case_id,
                    GapMatrixRecord.is_current.is_(True),
                    GapMatrixRecord.analysis_status == "valid",
                )
                .order_by(GapMatrixRecord.version.desc())
                .limit(1)
            ).scalar_one_or_none()
            if record is None:
                has_stale = (
                    self._db.execute(
                        select(GapMatrixRecord.id).where(
                            GapMatrixRecord.case_id == case_id,
                            GapMatrixRecord.analysis_status == "stale",
                        )
                    ).first()
                    is not None
                )
                if has_stale:
                    raise NotFoundError(
                        "No valid current GapMatrix exists; previous gap analysis became stale "
                        "after source updates. Re-run gap analysis."
                    )
                raise NotFoundError("No GapMatrix has been generated for this case yet.")

        validated = GapMatrix.model_validate(record.matrix_json)
        return record, validated

    def list_plans(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
        status_filter: PlanStatus | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[IntegrationCase, list[IntegrationPlan], int, int | None]:
        """Return case, paginated IntegrationPlan version history, and active version."""
        case = self.get_case_in_workspace(case_id=case_id, workspace_id=workspace_id)

        conditions = [IntegrationPlan.case_id == case_id]
        if status_filter is not None:
            conditions.append(IntegrationPlan.status == status_filter)

        total = int(
            self._db.execute(
                select(func.count()).select_from(IntegrationPlan).where(*conditions)
            ).scalar_one()
        )
        rows = list(
            self._db.execute(
                select(IntegrationPlan)
                .where(*conditions)
                .order_by(IntegrationPlan.version.desc())
                .limit(limit)
                .offset(offset)
            ).scalars()
        )
        current_ver = self._db.execute(
            select(IntegrationPlan.version).where(
                IntegrationPlan.case_id == case_id,
                IntegrationPlan.is_current.is_(True),
                IntegrationPlan.status.notin_(("stale", "invalid", "rejected", "superseded")),
            )
        ).scalar_one_or_none()
        return case, rows, total, current_ver

    def get_plan(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
        version: int | None = None,
    ) -> tuple[IntegrationCase, IntegrationPlan, list[PlanStep], list[PlanApproval]]:
        """Return case, plan version (or active current), normalized steps, and ledger."""
        case = self.get_case_in_workspace(case_id=case_id, workspace_id=workspace_id)
        if version is not None:
            plan = self._db.execute(
                select(IntegrationPlan).where(
                    IntegrationPlan.case_id == case_id,
                    IntegrationPlan.version == version,
                )
            ).scalar_one_or_none()
            if plan is None:
                raise NotFoundError(
                    f"IntegrationPlan version {version} was not found for this case."
                )
        else:
            plan = self._db.execute(
                select(IntegrationPlan)
                .where(
                    IntegrationPlan.case_id == case_id,
                    IntegrationPlan.is_current.is_(True),
                    IntegrationPlan.status.in_(
                        ("ready_for_review", "awaiting_approval", "approved", "changes_requested")
                    ),
                )
                .order_by(IntegrationPlan.version.desc())
                .limit(1)
            ).scalar_one_or_none()
            if plan is None:
                has_stale = (
                    self._db.execute(
                        select(IntegrationPlan.id).where(
                            IntegrationPlan.case_id == case_id,
                            IntegrationPlan.status == "stale",
                        )
                    ).first()
                    is not None
                )
                if has_stale:
                    raise NotFoundError(
                        "No valid current IntegrationPlan exists; previous plan became stale "
                        "after upstream source or GapMatrix updates."
                    )
                raise NotFoundError("No IntegrationPlan has been generated for this case yet.")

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
        return case, plan, steps, approvals
