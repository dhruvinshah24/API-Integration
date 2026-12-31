"""ExecutionWorker handler for deterministic ServiceSpec vs CapabilityMap gap analysis."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.errors import ConflictError, ValidationDomainError
from app.db.models.case import IntegrationCase
from app.db.models.documentation import DocumentationSource
from app.db.models.planning import GapMatrixRecord
from app.db.models.repository import RepositorySource
from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import ServiceSpec
from app.services.audit.service import AuditService
from app.services.planning.gap_matcher import GapMatcher
from app.services.planning.provenance_validator import validate_gap_matrix_provenance
from app.services.planning.service import PlanningService
from app.services.workflow.readiness import invalidate_stale_integration_plans
from app.services.workflow.state_machine import WorkflowState, validate_transition
from app.worker.registry import JobExecutionContext, PermanentJobError


class AnalyseGapsHandler:
    """Build, validate, and version deterministic GapMatrix outputs inside ExecutionWorker."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: sessionmaker[Session],
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory

    def execute(self, payload: dict[str, Any], ctx: JobExecutionContext) -> dict[str, Any]:
        """Run deterministic gap matching, validate provenance, and persist versioned GapMatrix."""
        ctx.check_abort()
        ctx.update_progress(15, "loading_spec_and_capability_map")

        with self._session_factory() as session:
            case = session.get(IntegrationCase, ctx.case_id)
            if case is None:
                raise PermanentJobError(f"Integration case '{ctx.case_id}' was not found.")

            try:
                latest_spec, latest_cap = PlanningService(
                    session, self._settings
                ).validate_gap_analysis_inputs(case=case)
            except (ValidationDomainError, ConflictError) as exc:
                raise PermanentJobError(str(exc)) from exc

            if latest_spec.case_id != ctx.case_id or latest_cap.case_id != ctx.case_id:
                raise PermanentJobError("Artifact case_id ownership mismatch.")

            repo_row = session.get(RepositorySource, latest_cap.repository_source_id)
            if repo_row is None or repo_row.case_id != ctx.case_id:
                raise PermanentJobError("RepositorySource missing or mismatched for CapabilityMap.")

            doc_source_ids = {
                str(sid)
                for sid in session.execute(
                    select(DocumentationSource.id).where(DocumentationSource.case_id == ctx.case_id)
                ).scalars()
            }
            manifest_paths = {
                str(entry["relative_path"])
                for entry in (repo_row.files_manifest_json or [])
                if isinstance(entry, dict) and isinstance(entry.get("relative_path"), str)
            }

            spec_model = ServiceSpec.model_validate(latest_spec.spec_json)
            cap_model = CapabilityMap.model_validate(latest_cap.map_json)
            spec_id = latest_spec.id
            spec_ver = latest_spec.version
            spec_hash = latest_spec.doc_bundle_hash
            cap_id = latest_cap.id
            cap_ver = latest_cap.version
            cap_hash = latest_cap.snapshot_hash
            repo_src_id = str(latest_cap.repository_source_id)

        ctx.check_abort()
        ctx.update_progress(50, "running_deterministic_gap_matcher")

        matcher = GapMatcher(
            engine_version=self._settings.gap_engine_version,
            rules_version=self._settings.gap_rules_version,
        )
        matrix = matcher.build_gap_matrix(
            service_spec_id=str(spec_id),
            service_spec_version=spec_ver,
            doc_bundle_hash=spec_hash,
            spec=spec_model,
            capability_map_id=str(cap_id),
            capability_map_version=cap_ver,
            snapshot_hash=cap_hash,
            capability_map=cap_model,
        )

        ctx.check_abort()
        ctx.update_progress(75, "validating_provenance")

        try:
            validate_gap_matrix_provenance(
                matrix=matrix,
                expected_service_spec_id=str(spec_id),
                expected_doc_bundle_hash=spec_hash,
                expected_capability_map_id=str(cap_id),
                expected_snapshot_hash=cap_hash,
                expected_repo_source_id=repo_src_id,
                valid_doc_source_ids=doc_source_ids,
                capability_map=cap_model,
                allowed_repo_files=manifest_paths or None,
            )
        except ValidationDomainError as exc:
            raise PermanentJobError(str(exc)) from exc

        ctx.check_abort()
        ctx.update_progress(90, "persisting_gap_matrix")

        with self._session_factory() as session:
            locked_case = session.execute(
                select(IntegrationCase).where(IntegrationCase.id == ctx.case_id).with_for_update()
            ).scalar_one_or_none()
            if locked_case is None:
                raise PermanentJobError(f"Integration case '{ctx.case_id}' no longer exists.")

            try:
                cur_spec, cur_cap = PlanningService(
                    session, self._settings
                ).validate_gap_analysis_inputs(case=locked_case)
            except (ValidationDomainError, ConflictError) as exc:
                raise PermanentJobError(str(exc)) from exc

            if (
                cur_spec.id != spec_id
                or cur_spec.doc_bundle_hash != spec_hash
                or cur_cap.id != cap_id
                or cur_cap.snapshot_hash != cap_hash
            ):
                raise PermanentJobError(
                    "Underlying documentation or repository inputs changed concurrently during "
                    "gap analysis; aborting stale GapMatrix write."
                )

            existing_same = session.execute(
                select(GapMatrixRecord).where(
                    GapMatrixRecord.case_id == ctx.case_id,
                    GapMatrixRecord.is_current.is_(True),
                    GapMatrixRecord.analysis_status == "valid",
                    GapMatrixRecord.input_fingerprint == matrix.input_fingerprint,
                )
            ).scalar_one_or_none()

            audit = AuditService(session)
            reused = False
            if existing_same is not None:
                gap_row = existing_same
                reused = True
                next_version = existing_same.version
            else:
                prior_current = list(
                    session.execute(
                        select(GapMatrixRecord).where(
                            GapMatrixRecord.case_id == ctx.case_id,
                            GapMatrixRecord.is_current.is_(True),
                        )
                    ).scalars()
                )
                for prior in prior_current:
                    prior.is_current = False

                max_ver = session.execute(
                    select(func.coalesce(func.max(GapMatrixRecord.version), 0)).where(
                        GapMatrixRecord.case_id == ctx.case_id
                    )
                ).scalar_one()
                next_version = int(max_ver) + 1

                gap_row = GapMatrixRecord(
                    case_id=ctx.case_id,
                    service_spec_id=spec_id,
                    capability_map_id=cap_id,
                    created_by_job_id=ctx.job_id,
                    version=next_version,
                    service_spec_version=spec_ver,
                    capability_map_version=cap_ver,
                    doc_bundle_hash=spec_hash,
                    snapshot_hash=cap_hash,
                    engine_version=matrix.engine_version,
                    rules_version=matrix.rules_version,
                    input_fingerprint=matrix.input_fingerprint,
                    analysis_status="valid",
                    is_current=True,
                    primary_framework=matrix.primary_framework,
                    summary_json=matrix.summary.model_dump(mode="json"),
                    matrix_json=matrix.model_dump(mode="json"),
                )
                session.add(gap_row)
                session.flush()

                invalidate_stale_integration_plans(
                    session,
                    case=locked_case,
                    actor_type="worker",
                    actor_id=None,
                    reason=f"Replaced GapMatrix with version {next_version}",
                    active_doc_hash=spec_hash,
                    active_snapshot_hash=cap_hash,
                    service_spec_version=spec_ver,
                    capability_map_version=cap_ver,
                    active_gap_matrix_id=gap_row.id,
                    active_gap_matrix_version=next_version,
                    active_gap_fingerprint=matrix.input_fingerprint,
                )

            if (
                locked_case.status
                in {
                    WorkflowState.PLAN_READY.value,
                    WorkflowState.AWAITING_APPROVAL.value,
                    WorkflowState.APPROVED.value,
                }
                and not reused
            ):
                prev_status = locked_case.status
                prev_stage = locked_case.current_stage
                stale_stage = validate_transition(
                    current_state=WorkflowState(prev_status),
                    target_state=WorkflowState.STALE,
                )
                locked_case.status = WorkflowState.STALE.value
                locked_case.current_stage = stale_stage
                audit.record_event(
                    actor_type="worker",
                    actor_id=None,
                    case_id=locked_case.id,
                    event_type="case.state_transitioned",
                    resource_type="integration_case",
                    resource_id=locked_case.id,
                    details={
                        "from_status": prev_status,
                        "to_status": locked_case.status,
                        "from_stage": prev_stage,
                        "to_stage": stale_stage,
                        "reason": f"GapMatrix replaced by v{next_version}",
                    },
                )

            if locked_case.status in {WorkflowState.REPO_ANALYSED.value, WorkflowState.STALE.value}:
                prev_status = locked_case.status
                prev_stage = locked_case.current_stage
                next_stage = validate_transition(
                    current_state=WorkflowState(prev_status),
                    target_state=WorkflowState.GAPS_IDENTIFIED,
                )
                locked_case.status = WorkflowState.GAPS_IDENTIFIED.value
                locked_case.current_stage = next_stage
                audit.record_event(
                    actor_type="worker",
                    actor_id=None,
                    case_id=locked_case.id,
                    event_type="case.state_transitioned",
                    resource_type="integration_case",
                    resource_id=locked_case.id,
                    details={
                        "from_status": prev_status,
                        "to_status": locked_case.status,
                        "from_stage": prev_stage,
                        "to_stage": next_stage,
                        "reason": f"GapMatrix v{next_version} persisted by worker",
                    },
                )

            audit.record_event(
                actor_type="worker",
                actor_id=None,
                case_id=locked_case.id,
                event_type="gap_analysis.reused" if reused else "gap_analysis.completed",
                resource_type="gap_matrix",
                resource_id=gap_row.id,
                details={
                    "version": next_version,
                    "reused": reused,
                    "input_fingerprint": matrix.input_fingerprint,
                    "service_spec_version": spec_ver,
                    "capability_map_version": cap_ver,
                    "summary": matrix.summary.model_dump(mode="json"),
                    "requested_payload_version": payload.get("service_spec_version"),
                },
            )
            session.commit()

        return {
            "gap_matrix_version": next_version,
            "reused": reused,
            "input_fingerprint": matrix.input_fingerprint,
            "service_spec_version": spec_ver,
            "capability_map_version": cap_ver,
            "primary_framework": matrix.primary_framework,
            "summary": matrix.summary.model_dump(mode="json"),
        }
