"""ExecutionWorker handler for structured, versioned IntegrationPlan generation (Phase 4.3)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.errors import ConflictError, ValidationDomainError
from app.core.logging import redact_string
from app.db.models.case import IntegrationCase
from app.db.models.documentation import DocumentationSource
from app.db.models.job import Job
from app.db.models.planning import AiPlanRun, IntegrationPlan, PlanStep
from app.db.models.repository import RepositorySource
from app.schemas.ai import (
    ApprovedPlanDeferral,
    GeneratePlanRequest,
    IntegrationPlanDraft,
    PlanDeferralRequest,
)
from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import ServiceSpec
from app.schemas.planning import GapMatrix
from app.services.ai import (
    AIProvider,
    AIProviderError,
    AIServiceRunner,
)
from app.services.ai.review_coordinator import InvestigationOnlyError
from app.services.ai.review_ledger import JobReviewLedger
from app.services.ai.runner import PlanReviewExecution
from app.services.audit.service import AuditService
from app.services.planning.design_package import FILES
from app.services.planning.developer_guide import read_planning_sources, with_developer_guidance
from app.services.planning.endpoint_targets import with_endpoint_targets
from app.services.planning.first_pass import advisory_only, from_archive, planning_notes
from app.services.planning.plan_compiler import compile_reviewed_plan
from app.services.planning.plan_review import build_plan_facts
from app.services.planning.provenance_validator import validate_gap_matrix_provenance
from app.services.planning.service import PlanningService, compute_service_spec_fingerprint
from app.services.planning.test_candidates import existing_payload_tests
from app.services.workflow.state_machine import WorkflowState, validate_transition
from app.worker.registry import JobExecutionContext, PermanentJobError


class GeneratePlanHandler:
    """Generate, validate, and version IntegrationPlan rows using Phase 4.2 AIServiceRunner."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: sessionmaker[Session],
        provider: AIProvider | None = None,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._provider = provider

    def execute(self, payload: dict[str, Any], ctx: JobExecutionContext) -> dict[str, Any]:
        """Generate a validated ready_for_review IntegrationPlan from current valid GapMatrix."""
        ctx.check_abort()
        ctx.update_progress(15, "loading_valid_gap_matrix")

        with self._session_factory() as session:
            case = session.get(IntegrationCase, ctx.case_id)
            if case is None:
                raise PermanentJobError(f"Integration case '{ctx.case_id}' was not found.")
            saved = session.scalar(
                select(IntegrationPlan).where(
                    IntegrationPlan.case_id == ctx.case_id,
                    IntegrationPlan.created_by_job_id == ctx.job_id,
                )
            )
            if saved is not None:
                return {
                    "plan_id": str(saved.id),
                    "plan_version": saved.version,
                    "status": saved.status,
                    "gap_matrix_version": saved.gap_matrix_version,
                    "gap_input_fingerprint": saved.gap_input_fingerprint,
                    "provider": saved.provider,
                    "model_name": saved.model_name,
                    "prompt_template_version": saved.prompt_template_version,
                    "ai_plan_run_id": str(saved.ai_plan_run_id),
                    "steps_count": len(saved.plan_json["api_integration_steps"]),
                }

            try:
                gap_row, spec_row, cap_row = PlanningService(
                    session, self._settings
                ).validate_plan_generation_inputs(case=case)
            except (ValidationDomainError, ConflictError) as exc:
                raise PermanentJobError(str(exc)) from exc

            repo_row = session.get(RepositorySource, cap_row.repository_source_id)
            if repo_row is None or repo_row.case_id != ctx.case_id:
                raise PermanentJobError("RepositorySource missing or mismatched for CapabilityMap.")

            doc_source_ids = {
                str(sid)
                for sid in session.execute(
                    select(DocumentationSource.id).where(DocumentationSource.case_id == ctx.case_id)
                ).scalars()
            }
            archive_path = repo_row.storage_rel_path
            manifest = {
                str(entry["relative_path"]): str(entry.get("sha256", ""))
                for entry in (repo_row.files_manifest_json or [])
                if isinstance(entry, dict) and isinstance(entry.get("relative_path"), str)
            }
            manifest_paths = set(manifest)

            spec_model = ServiceSpec.model_validate(spec_row.spec_json)
            cap_model = CapabilityMap.model_validate(cap_row.map_json)
            gap_model = GapMatrix.model_validate(gap_row.matrix_json)
            deferrals: tuple[ApprovedPlanDeferral, ...] = ()
            scoped_request = GeneratePlanRequest()
            if payload.get("implementation_targets") or payload.get("supporting_tests"):
                scope_job = session.get(Job, ctx.job_id)
                if (
                    scope_job is None
                    or scope_job.case_id != ctx.case_id
                    or scope_job.payload_json != payload
                    or payload.get("gap_matrix_id") != str(gap_row.id)
                    or payload.get("gap_input_fingerprint") != gap_row.input_fingerprint
                ):
                    raise PermanentJobError("Requested scope differs from the pinned GapMatrix.")
                try:
                    scoped_request = GeneratePlanRequest.model_validate({
                        "implementation_targets": payload.get("implementation_targets", []),
                        "supporting_tests": payload.get("supporting_tests", []),
                    })
                except ValidationError as exc:
                    raise PermanentJobError("Invalid scoped plan generation request.") from exc
            if payload.get("human_deferrals"):
                job = session.get(Job, ctx.job_id)
                if (
                    job is None
                    or job.case_id != ctx.case_id
                    or job.payload_json != payload
                    or payload.get("gap_matrix_id") != str(gap_row.id)
                    or payload.get("gap_input_fingerprint") != gap_row.input_fingerprint
                ):
                    raise PermanentJobError("Human deferrals no longer match the pinned GapMatrix.")
                try:
                    decisions = TypeAdapter(list[PlanDeferralRequest]).validate_python(
                        payload["human_deferrals"]
                    )
                except ValidationError as exc:
                    raise PermanentJobError("Invalid human deferral request.") from exc
                deferrals = tuple(
                    ApprovedPlanDeferral(actor_id=job.created_by, **decision.model_dump())
                    for decision in decisions
                )
            spec_fingerprint = compute_service_spec_fingerprint(spec_row)

            workspace_id = case.workspace_id
            case_title = case.title
            case_goal = case.goal
            gap_id = gap_row.id
            gap_ver = gap_row.version
            gap_fingerprint = gap_row.input_fingerprint
            spec_id = spec_row.id
            spec_ver = spec_row.version
            spec_hash = spec_row.doc_bundle_hash
            cap_id = cap_row.id
            cap_ver = cap_row.version
            cap_hash = cap_row.snapshot_hash
            repo_src_id = str(cap_row.repository_source_id)

        try:
            validate_gap_matrix_provenance(
                matrix=gap_model,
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
            raise PermanentJobError(
                f"GapMatrix v{gap_ver} failed provenance integrity verification: {exc}"
            ) from exc

        ctx.check_abort()
        ctx.update_progress(45, "running_ai_service_planner")

        prompt_version_raw = payload.get("prompt_template_version")
        prompt_template_version = (
            prompt_version_raw.strip()
            if isinstance(prompt_version_raw, str) and prompt_version_raw.strip()
            else None
        )

        facts = build_plan_facts(spec_model, gap_model, cap_model, manifest_paths)
        targets = frozenset(scoped_request.implementation_targets)
        tests = tuple(scoped_request.supporting_tests)
        try:
            sources = read_planning_sources(self._settings, archive_path, cap_model, manifest)
            discovered_tests = (
                existing_payload_tests(facts, cap_model, targets, sources) if not tests else ()
            )
            facts = with_developer_guidance(
                facts, cap_model, spec_model, sources, tests or discovered_tests
            )
            facts = planning_notes(facts, spec_model, cap_model)
            if not (targets or tests or deferrals):
                facts = with_endpoint_targets(facts, cap_model, spec_model, sources)
        except AIProviderError as exc:
            raise PermanentJobError(redact_string(str(exc))[:500]) from exc
        del sources

        def compile_plan(candidate: IntegrationPlanDraft) -> IntegrationPlanDraft:
            return compile_reviewed_plan(
                candidate, facts, trusted_deferrals=deferrals,
                implementation_targets=targets,
                supporting_tests=tests,
                discovered_tests=discovered_tests,
            )

        with self._session_factory() as ai_session:
            ai_runner = AIServiceRunner(
                db=ai_session,
                settings=self._settings,
                provider=self._provider,
                commit_progress=True,
            )
            try:
                ai_result = ai_runner.run_plan_draft(
                    workspace_id=workspace_id,
                    case_id=ctx.case_id,
                    gap_matrix_id=gap_id,
                    gap_matrix_version=gap_ver,
                    gap_input_fingerprint=gap_fingerprint,
                    integration_title=case_title,
                    integration_goal=case_goal,
                    spec=spec_model,
                    capability_map=cap_model,
                    gap_matrix=gap_model,
                    repo_manifest_files=manifest_paths,
                    valid_doc_source_ids=doc_source_ids,
                    created_by_job_id=ctx.job_id,
                    prompt_template_version=prompt_template_version,
                    review=PlanReviewExecution(
                        facts=facts,
                        compile_plan=compile_plan,
                        ledger=JobReviewLedger(self._session_factory, ctx, self._settings),
                        check_abort=ctx.check_abort,
                    ),
                )
            except AIProviderError as exc:
                ai_session.commit()
                # A validated investigation stop can yield a separate read-only report.
                # Never publish an IntegrationPlan or mutate a previous approval here.
                if (isinstance(exc, InvestigationOnlyError) and not (targets or tests or deferrals)
                        and advisory_only(gap_model, exc.draft)):
                    ctx.check_abort()
                    service = PlanningService(ai_session, self._settings)
                    current = service.get_case_in_workspace(
                        case_id=ctx.case_id, workspace_id=workspace_id,
                    )
                    latest, _, _ = service.validate_plan_generation_inputs(case=current)
                    if (latest.id != gap_id or latest.input_fingerprint != gap_fingerprint
                            or payload.get("gap_matrix_id") != str(gap_id)
                            or payload.get("gap_input_fingerprint") != gap_fingerprint
                            or current.goal != case_goal):
                        raise PermanentJobError("Design inputs changed during generation.") from exc
                    from dataclasses import asdict

                    from app.services.planning.submission_design import provider_label

                    design = from_archive(
                        gap_model, spec_model, cap_model, case_goal or "", self._settings,
                        archive_path, manifest,
                    )
                    if not design.proposals:
                        # The compiled investigation draft remains in the review ledger.
                        # Do not advertise a successful design without a justified component.
                        reason = " ".join(design.questions[:2])
                        raise PermanentJobError(
                            f"{exc} Incomplete draft. {redact_string(reason)[:340]}"
                        ) from exc
                    run = ai_session.scalar(select(AiPlanRun).where(
                        AiPlanRun.case_id == ctx.case_id, AiPlanRun.created_by_job_id == ctx.job_id
                    ).order_by(AiPlanRun.created_at.desc()).limit(1))
                    if not run:
                        raise PermanentJobError("Design provider record missing.") from exc
                    from app.services.planning.pair_quality import bundle
                    from app.services.planning.reports import ReportContext
                    report_context = ReportContext(
                        case_title, case_goal or "", spec_model.title,
                        latest.capability_map.repository_source.original_filename,
                    )
                    bundle(report_context, gap_model, design, gap_ver, str(ctx.job_id))
                    return {
                        "provider": run.provider, "model_name": run.model_name,
                        "prompt_template_version": run.prompt_template_version,
                        "context_truncated": run.context_truncated,
                        "ai_plan_run_id": str(run.id), "generation_mode": "deterministic_design",
                        "design": asdict(design), "reports": list(FILES),
                        "provider_title": provider_label(spec_model),
                        "target_repository": (
                            latest.capability_map.repository_source.original_filename
                        ),
                        "status": "design_only", "review_stop": "no_executable_scope",
                        "steps_count": 0, "design_sha256": design.digest(),
                        "design_version": design.version, "gap_matrix_id": str(gap_id),
                        "gap_matrix_version": gap_ver, "gap_input_fingerprint": gap_fingerprint,
                        "investigations": len(facts.actionable),
                        "proposed_components": len(design.proposals),
                    }
                # The durable call ledger is bound to this job. Never dispatch a
                # new provider sequence automatically after a failed review.
                raise PermanentJobError(redact_string(str(exc))[:500]) from exc
            ai_session.commit()

        ctx.check_abort()
        ctx.update_progress(80, "verifying_plan_provenance")

        validated_draft = ai_result.draft
        if validated_draft.ai_review is None or validated_draft.ai_review.status != "passed":
            raise PermanentJobError("The plan did not pass bounded review.")

        ctx.check_abort()
        from app.services.planning.reports import ReportContext, verify_publication

        try:
            verify_publication(
                validated_draft, gap_model,
                ReportContext(case_title, "", spec_model.title, "Pinned repository"),
            )
        except ValidationDomainError as exc:
            raise PermanentJobError(redact_string(str(exc))[:500]) from exc
        ctx.update_progress(92, "persisting_integration_plan")

        with self._session_factory() as session:
            locked_case = session.execute(
                select(IntegrationCase).where(IntegrationCase.id == ctx.case_id).with_for_update()
            ).scalar_one_or_none()
            if locked_case is None:
                raise PermanentJobError(f"Integration case '{ctx.case_id}' no longer exists.")
            lease = session.scalar(select(Job).where(Job.id == ctx.job_id).with_for_update())
            if (
                lease is None
                or lease.status != "running"
                or lease.lease_owner != ctx.worker_id
                or lease.attempts != ctx.attempt
                or lease.lease_expires_at is None
                or lease.lease_expires_at <= datetime.now(UTC)
            ):
                raise PermanentJobError("The reviewed plan lost its authorization to publish.")

            try:
                cur_gap, cur_spec, cur_cap = PlanningService(
                    session, self._settings
                ).validate_plan_generation_inputs(case=locked_case)
            except (ValidationDomainError, ConflictError) as exc:
                AuditService(session).record_standalone_event(
                    actor_type="worker",
                    actor_id=None,
                    case_id=ctx.case_id,
                    event_type="plan.generation_failed",
                    resource_type="integration_case",
                    resource_id=ctx.case_id,
                    details={
                        "reason": str(exc),
                        "ai_plan_run_id": str(ai_result.run_summary.id),
                    },
                )
                raise PermanentJobError(str(exc)) from exc

            if (
                cur_gap.id != gap_id
                or cur_gap.version != gap_ver
                or cur_gap.input_fingerprint != gap_fingerprint
                or cur_spec.id != spec_id
                or cur_spec.doc_bundle_hash != spec_hash
                or cur_cap.id != cap_id
                or cur_cap.snapshot_hash != cap_hash
            ):
                AuditService(session).record_standalone_event(
                    actor_type="worker",
                    actor_id=None,
                    case_id=ctx.case_id,
                    event_type="plan.generation_failed",
                    resource_type="integration_case",
                    resource_id=ctx.case_id,
                    details={
                        "reason": (
                            "Inputs or GapMatrix changed concurrently during plan generation."
                        ),
                        "expected_gap_version": gap_ver,
                        "current_gap_version": cur_gap.version,
                        "ai_plan_run_id": str(ai_result.run_summary.id),
                    },
                )
                raise PermanentJobError(
                    "Underlying inputs or GapMatrix changed concurrently during AI plan "
                    "generation; aborting stale IntegrationPlan write."
                )

            prior_current = list(
                session.execute(
                    select(IntegrationPlan).where(
                        IntegrationPlan.case_id == ctx.case_id,
                        IntegrationPlan.is_current.is_(True),
                    )
                ).scalars()
            )
            for prior in prior_current:
                prior.is_current = False
                if prior.status in {"ready_for_review", "awaiting_approval", "changes_requested"}:
                    prior.status = "superseded"

            max_ver = session.execute(
                select(func.coalesce(func.max(IntegrationPlan.version), 0)).where(
                    IntegrationPlan.case_id == ctx.case_id
                )
            ).scalar_one()
            next_version = int(max_ver) + 1
            generated_at = datetime.now(UTC)

            plan_row = IntegrationPlan(
                workspace_id=locked_case.workspace_id,
                case_id=locked_case.id,
                version=next_version,
                gap_matrix_id=gap_id,
                gap_matrix_version=gap_ver,
                service_spec_id=spec_id,
                service_spec_version=spec_ver,
                capability_map_id=cap_id,
                capability_map_version=cap_ver,
                gap_input_fingerprint=gap_fingerprint,
                service_spec_fingerprint=spec_fingerprint,
                doc_bundle_hash=spec_hash,
                snapshot_hash=cap_hash,
                ai_plan_run_id=ai_result.run_summary.id,
                created_by_job_id=ctx.job_id,
                provider=ai_result.run_summary.provider,
                model_name=ai_result.run_summary.model_name,
                prompt_template_id=ai_result.prompt_template.template_id,
                prompt_template_version=ai_result.prompt_template.version,
                primary_framework=gap_model.primary_framework,
                plan_json=validated_draft.model_dump(mode="json"),
                status="ready_for_review",
                is_current=True,
                generated_at=generated_at,
            )
            session.add(plan_row)
            session.flush()

            for step in validated_draft.api_integration_steps:
                session.add(
                    PlanStep(
                        plan_id=plan_row.id,
                        case_id=locked_case.id,
                        step_id=step.step_id,
                        step_order=step.step_order,
                        title=step.title,
                        description=step.description,
                        depends_on_json=list(step.depends_on),
                        target_requirement_ids_json=list(step.target_requirement_ids),
                        affected_files_json=list(step.affected_files),
                        acceptance_criteria_json=list(step.acceptance_criteria),
                        doc_source_ids_json=list(step.doc_source_ids),
                        epistemic_status=step.epistemic_status,
                    )
                )

            run_record = session.get(AiPlanRun, ai_result.run_summary.id)
            if run_record is not None:
                run_record.integration_plan_id = plan_row.id
                run_record.integration_plan_version = next_version

            locked_case.active_plan_version = next_version
            audit = AuditService(session)
            if locked_case.status == WorkflowState.APPROVED.value:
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
                        "reason": f"Superseded by unapproved IntegrationPlan v{next_version}",
                    },
                )
            if locked_case.status in {
                WorkflowState.GAPS_IDENTIFIED.value,
                WorkflowState.STALE.value,
                WorkflowState.NEEDS_CLARIFICATION.value,
                WorkflowState.AWAITING_APPROVAL.value,
            }:
                prev_status = locked_case.status
                prev_stage = locked_case.current_stage
                next_stage = validate_transition(
                    current_state=WorkflowState(prev_status),
                    target_state=WorkflowState.PLAN_READY,
                )
                locked_case.status = WorkflowState.PLAN_READY.value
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
                        "reason": f"IntegrationPlan v{next_version} generated by worker",
                    },
                )

            audit.record_event(
                actor_type="worker",
                actor_id=None,
                case_id=locked_case.id,
                event_type="plan.generated",
                resource_type="integration_plan",
                resource_id=plan_row.id,
                details={
                    "version": next_version,
                    "status": "ready_for_review",
                    "gap_matrix_id": str(gap_id),
                    "gap_matrix_version": gap_ver,
                    "gap_input_fingerprint": gap_fingerprint,
                    "service_spec_version": spec_ver,
                    "capability_map_version": cap_ver,
                    "provider": plan_row.provider,
                    "model_name": plan_row.model_name,
                    "prompt_template_id": plan_row.prompt_template_id,
                    "prompt_template_version": plan_row.prompt_template_version,
                    "ai_plan_run_id": str(ai_result.run_summary.id),
                    "steps_count": len(validated_draft.api_integration_steps),
                    "ai_review": validated_draft.ai_review.model_dump(mode="json"),
                },
            )
            session.commit()

        return {
            "plan_id": str(plan_row.id),
            "plan_version": next_version,
            "status": "ready_for_review",
            "gap_matrix_version": gap_ver,
            "gap_input_fingerprint": gap_fingerprint,
            "provider": plan_row.provider,
            "model_name": plan_row.model_name,
            "prompt_template_version": plan_row.prompt_template_version,
            "ai_plan_run_id": str(ai_result.run_summary.id),
            "steps_count": len(validated_draft.api_integration_steps),
        }
