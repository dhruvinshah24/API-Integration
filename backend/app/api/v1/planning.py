"""Gap analysis, IntegrationPlan generation, and human review ledger APIs (Phase 4.1–4.4)."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Path, Query, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import ActorContext, get_current_actor, require_developer_or_admin
from app.core.config import Settings, get_settings
from app.core.errors import ConflictError, NotFoundError, ValidationDomainError
from app.db.models.case import IntegrationCase
from app.db.models.job import Job
from app.db.models.planning import GapMatrixRecord
from app.db.session import get_db
from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import ServiceSpec
from app.schemas.job import JobResponse
from app.schemas.planning import (
    GapAnalysisRequest,
    GapMatrix,
    GapMatrixResponse,
    GapStatus,
    GapSummaryCounts,
    GeneratePlanRequest,
    IntegrationPlanListResponse,
    IntegrationPlanResponse,
    PlanApprovalResponse,
    PlanDecisionListResponse,
    PlanDecisionRequest,
    PlanStatus,
    PlanSubmitRequest,
)
from app.services.planning.design_package import FILES, design_view, enrich_design, render
from app.services.planning.developer_review import (
    ReviewRequest,
    append_revision,
    compile_revision,
    history,
    prompts,
)
from app.services.planning.evidence_review import review_notes, reviewed_matrix
from app.services.planning.first_pass import (
    LEGACY_VERSION,
    PREVIOUS_VERSION,
    V6,
    V7,
    V8,
    V9,
    from_archive,
)
from app.services.planning.first_pass import VERSION as FIRST_PASS_VERSION
from app.services.planning.laravel_design import LaravelDesign, build_design
from app.services.planning.laravel_layout import VERSION as LAYOUT_VERSION
from app.services.planning.laravel_layout import layout_from_archive
from app.services.planning.reports import (
    DOCX_MEDIA,
    ReportContext,
    gap_report,
    plan_markdown,
    plan_report,
    reviewed_design_report,
)
from app.services.planning.service import PlanningService
from app.services.policy import PlanApprovalService

router = APIRouter(prefix="/integrations/{case_id}", tags=["planning"])


def _validate_idempotency_key(idempotency_key: str | None) -> str:
    if not idempotency_key or not idempotency_key.strip():
        raise ValidationDomainError("Idempotency-Key header is required.")
    clean_key = idempotency_key.strip()
    if len(clean_key) > 255:
        raise ValidationDomainError("Idempotency-Key must not exceed 255 characters.")
    return clean_key


def _optional_idempotency_key(idempotency_key: str | None) -> str | None:
    if idempotency_key is None:
        return None
    clean_key = idempotency_key.strip()
    if not clean_key:
        raise ValidationDomainError("Idempotency-Key header must not be blank.")
    if len(clean_key) > 255:
        raise ValidationDomainError("Idempotency-Key must not exceed 255 characters.")
    return clean_key


@router.post(
    "/gap-analysis",
    response_model=JobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def trigger_gap_analysis(
    case_id: uuid.UUID,
    request: Request,
    payload: GapAnalysisRequest | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Enqueue an idempotent background job to compute a deterministic GapMatrix."""
    clean_key = _validate_idempotency_key(idempotency_key)
    http_status, body, replayed = PlanningService(db, settings).enqueue_gap_analysis(
        case_id=case_id,
        workspace_id=actor.workspace_id,
        actor_id=actor.user_id,
        endpoint=request.url.path,
        idempotency_key=clean_key,
        max_attempts=payload.max_attempts if payload is not None else 3,
    )
    headers = {"X-Idempotency-Replayed": "true" if replayed else "false"}
    return JSONResponse(status_code=http_status, content=body, headers=headers)


@router.get("/gaps", response_model=GapMatrixResponse)
def get_gap_matrix(
    case_id: uuid.UUID,
    version: Annotated[int | None, Query(ge=1)] = None,
    gap_status: Annotated[GapStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> GapMatrixResponse:
    """Retrieve the latest valid GapMatrix (or explicit historical version) with item pagination."""
    record, matrix = PlanningService(db, settings).get_gap_matrix(
        case_id=case_id,
        workspace_id=actor.workspace_id,
        version=version,
    )
    matrix = reviewed_matrix(matrix)
    saved = _saved_design(db, record)
    filtered_items = (
        [item for item in matrix.items if item.status == gap_status]
        if gap_status is not None
        else list(matrix.items)
    )
    total_items = len(filtered_items)
    paged_items = filtered_items[offset : offset + limit]
    paged_matrix = matrix.model_copy(update={"items": paged_items})
    summary = GapSummaryCounts.model_validate(record.summary_json)
    return GapMatrixResponse(
        saved_design_job_id=saved[0] if saved else None,
        review_notes=_report_context(record).review_notes,
        id=record.id,
        case_id=record.case_id,
        service_spec_id=record.service_spec_id,
        capability_map_id=record.capability_map_id,
        created_by_job_id=record.created_by_job_id,
        version=record.version,
        service_spec_version=record.service_spec_version,
        capability_map_version=record.capability_map_version,
        doc_bundle_hash=record.doc_bundle_hash,
        snapshot_hash=record.snapshot_hash,
        engine_version=record.engine_version,
        rules_version=record.rules_version,
        input_fingerprint=record.input_fingerprint,
        analysis_status=record.analysis_status,
        is_current=record.is_current,
        primary_framework=record.primary_framework,
        summary=summary,
        matrix_json=paged_matrix,
        total_items=total_items,
        limit=limit,
        offset=offset,
        created_at=record.created_at,
    )


@router.post(
    "/plans",
    response_model=JobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def trigger_plan_generation(
    case_id: uuid.UUID,
    request: Request,
    payload: GeneratePlanRequest | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Enqueue an idempotent background job to generate a versioned IntegrationPlan."""
    clean_key = _validate_idempotency_key(idempotency_key)
    http_status, body, replayed = PlanningService(db, settings).enqueue_plan_generation(
        case_id=case_id,
        workspace_id=actor.workspace_id,
        actor_id=actor.user_id,
        endpoint=request.url.path,
        idempotency_key=clean_key,
        max_attempts=payload.max_attempts if payload is not None else 3,
        prompt_template_version=payload.prompt_template_version if payload is not None else None,
        human_deferrals=tuple(payload.human_deferrals) if payload is not None else (),
        implementation_targets=tuple(payload.implementation_targets) if payload else (),
        supporting_tests=tuple(payload.supporting_tests) if payload else (),
        expected_gap_input_fingerprint=(
            payload.expected_gap_input_fingerprint if payload is not None else None
        ),
    )
    headers = {"X-Idempotency-Replayed": "true" if replayed else "false"}
    return JSONResponse(status_code=http_status, content=body, headers=headers)


@router.get("/plans", response_model=IntegrationPlanListResponse)
def list_integration_plans(
    case_id: uuid.UUID,
    plan_status: Annotated[PlanStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> IntegrationPlanListResponse:
    """List paginated IntegrationPlan versions, review states, and applicability metadata."""
    case, rows, total, current_version = PlanningService(db, settings).list_plans(
        case_id=case_id,
        workspace_id=actor.workspace_id,
        status_filter=plan_status,
        limit=limit,
        offset=offset,
    )
    approval_svc = PlanApprovalService(db, settings)
    return IntegrationPlanListResponse(
        items=[approval_svc.build_plan_summary(case=case, plan=plan) for plan in rows],
        total=total,
        limit=limit,
        offset=offset,
        current_version=current_version,
    )


@router.get("/plans/current", response_model=IntegrationPlanResponse)
def get_current_integration_plan(
    case_id: uuid.UUID,
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> IntegrationPlanResponse:
    """Retrieve the active non-stale current IntegrationPlan with its approval history."""
    case, plan, steps, approvals = PlanningService(db, settings).get_plan(
        case_id=case_id,
        workspace_id=actor.workspace_id,
        version=None,
    )
    return PlanApprovalService(db, settings).build_plan_response(
        case=case,
        plan=plan,
        steps=steps,
        approvals=approvals,
    )


@router.get("/plans/{version}", response_model=IntegrationPlanResponse)
def get_integration_plan_version(
    case_id: uuid.UUID,
    version: Annotated[int, Path(ge=1)],
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> IntegrationPlanResponse:
    """Retrieve an explicit historical or current IntegrationPlan version."""
    case, plan, steps, approvals = PlanningService(db, settings).get_plan(
        case_id=case_id,
        workspace_id=actor.workspace_id,
        version=version,
    )
    return PlanApprovalService(db, settings).build_plan_response(
        case=case,
        plan=plan,
        steps=steps,
        approvals=approvals,
    )


def _download(content: bytes, filename: str, media_type: str = DOCX_MEDIA) -> Response:
    return Response(
        content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, no-store",
        },
    )


def _saved_design(db: Session, row: GapMatrixRecord) -> tuple[uuid.UUID, int] | None:
    """Only reference a successful job on these exact inputs, regardless of later retries."""
    if not row.is_current or row.analysis_status != "valid":
        return None
    result = Job.result_json
    saved = db.execute(select(Job.id, result["investigations"].as_integer()).where(
        Job.case_id == row.case_id, Job.job_type == "generate_plan", Job.status == "succeeded",
        result["status"].as_string() == "design_only",
        result["gap_matrix_id"].as_string() == str(row.id),
        result["gap_input_fingerprint"].as_string() == row.input_fingerprint,
    ).order_by(Job.created_at.desc(), Job.id.desc()).limit(1)).first()
    return (saved[0], saved[1]) if saved and isinstance(saved[1], int) else None


def _report_context(row: GapMatrixRecord) -> ReportContext:
    case = row.integration_case
    spec = row.service_specification
    capability = row.capability_map
    repository = capability.repository_source
    if any(record.case_id != case.id for record in (spec, capability, repository)):
        raise NotFoundError("Report source records were not found for this integration.")
    title = spec.spec_json.get("title")
    metadata = repository.retrieval_metadata or {}
    from app.services.planning.adjacent import adjacent_workflow

    paths = {entry["relative_path"] for entry in repository.files_manifest_json or []
             if isinstance(entry, dict) and isinstance(entry.get("relative_path"), str)}
    leads: tuple[str, ...] = ()
    if capability.snapshot_hash == row.snapshot_hash:
        leads = adjacent_workflow(
            CapabilityMap.model_validate(capability.map_json),
            ServiceSpec.model_validate(spec.spec_json), paths,
        )
    return ReportContext(
        project=case.title,
        goal=case.goal,
        api=title if isinstance(title, str) else None,
        repository=metadata.get("repository") or repository.original_filename,
        review_notes=(*review_notes(case.goal or "", spec.spec_json, paths), *leads),
    )


@router.get("/gaps/{version}/report.docx")
def download_gap_report(
    case_id: uuid.UUID,
    version: Annotated[int, Path(ge=1)],
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    service = PlanningService(db, settings)
    row, matrix = service.get_gap_matrix(
        case_id=case_id, workspace_id=actor.workspace_id, version=version
    )
    state = {
        "valid": "Current" if row.is_current else "Historical",
        "stale": "Outdated",
        "invalid": "Invalid",
    }[row.analysis_status]
    saved = _saved_design(db, row)
    note = (f"Design only · {saved[1]} investigations. New work describes missing evidence "
            "in the snapshot. Investigations require verification before any edits."
            if saved else None)
    context = _report_context(row)
    job = db.get(Job, saved[0]) if saved else None
    if (job and job.result_json and state == "Current"
            and job.result_json.get("design_version") == FIRST_PASS_VERSION):
        pinned, verified, design, _, _ = _verified_design(case_id, job.id, actor, settings, db)
        if pinned.id != row.id:
            raise ValidationDomainError("Gap Analysis changed during export.")
        return _download(
            render("gap.docx", context, verified, design, row.version, str(job.id)),
            f"gap-analysis-v{version}.docx",
        )
    if (job and job.result_json
            and job.result_json.get("design_version") in (V8, V9, FIRST_PASS_VERSION)):
        from dataclasses import replace

        from app.services.planning.submission_design import provider_label

        spec = ServiceSpec.model_validate(row.service_specification.spec_json)
        context = replace(context, api=provider_label(spec))
    return _download(
        gap_report(context, row.version, state, matrix, design_note=note),
        f"gap-analysis-v{version}.docx",
    )


def _verified_design(
    case_id: uuid.UUID, job_id: uuid.UUID, actor: ActorContext, settings: Settings, db: Session,
) -> tuple[GapMatrixRecord, GapMatrix, LaravelDesign, CapabilityMap, set[str]]:
    service = PlanningService(db, settings)
    case = service.get_case_in_workspace(case_id=case_id, workspace_id=actor.workspace_id)
    job = db.get(Job, job_id)
    if (not job or job.case_id != case.id or job.job_type != "generate_plan"
            or job.status != "succeeded" or not job.result_json
            or job.result_json.get("status") != "design_only"):
        raise NotFoundError("No design for this planning job.")
    row, spec, cap = service.validate_plan_generation_inputs(case=case)
    matrix = GapMatrix.model_validate(row.matrix_json)
    if (job.result_json.get("gap_matrix_id") != str(row.id)
            or job.result_json.get("gap_input_fingerprint") != row.input_fingerprint):
        raise ValidationDomainError("The design no longer matches the current Gap Analysis.")
    files = {item["relative_path"] for item in cap.repository_source.files_manifest_json or []
             if isinstance(item, dict) and isinstance(item.get("relative_path"), str)}
    service_spec = ServiceSpec.model_validate(spec.spec_json)
    capability = CapabilityMap.model_validate(cap.map_json)
    version = job.result_json.get("design_version")
    if version in (FIRST_PASS_VERSION, LEGACY_VERSION, PREVIOUS_VERSION, V6, V7, V8, V9):
        design = from_archive(
            matrix, service_spec, capability, case.goal or "", settings,
            cap.repository_source.storage_rel_path, {
                item["relative_path"]: str(item.get("sha256", ""))
                for item in cap.repository_source.files_manifest_json or []
                if isinstance(item, dict) and isinstance(item.get("relative_path"), str)
            }, version=version,
        )
    else:
        design = build_design(matrix, service_spec, capability, files, case.goal or "")
    if version in ("laravel-design-v2", LAYOUT_VERSION):
        design = enrich_design(design)
    if version == LAYOUT_VERSION:
        manifest = {
            item["relative_path"]: str(item.get("sha256", ""))
            for item in cap.repository_source.files_manifest_json or []
            if isinstance(item, dict) and isinstance(item.get("relative_path"), str)
        }
        design = layout_from_archive(
            design, service_spec, capability, settings, cap.repository_source.storage_rel_path,
            manifest,
        )
        if design.version != version:
            raise ValidationDomainError("Cannot verify the saved layout against the snapshot.")
    if job.result_json.get("design_sha256") != design.digest():
        raise ValidationDomainError("The design changed. Regenerate it before export.")
    return row, matrix, design, capability, files


@router.get("/plan-designs/{job_id}/reviews")
def get_design_reviews(
    case_id: uuid.UUID, job_id: uuid.UUID,
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    _, _, design, _, _ = _verified_design(case_id, job_id, actor, settings, db)
    return JSONResponse({"questions": prompts(design),
                         "history": history(db, case_id, job_id, design.digest())},
                        headers={"Cache-Control": "private, no-store"})


@router.get("/plan-designs/{job_id}/reviews/{revision}/{artifact}")
def download_reviewed_design(
    case_id: uuid.UUID, job_id: uuid.UUID, revision: Annotated[int, Path(ge=1)], artifact: str,
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    row, _, design, _, _ = _verified_design(case_id, job_id, actor, settings, db)
    rows = history(db, case_id, job_id, design.digest())
    if (artifact not in ("md", "docx") or len(rows) < revision
            or "plan" not in rows[revision - 1]):
        raise NotFoundError("No reviewed implementation plan at that revision.")
    saved = rows[revision - 1]
    content = reviewed_design_report(_report_context(row), saved, rows, artifact == "md")
    return _download(content, f"reviewed-plan-v{saved['plan']['version']}.{artifact}",
                     "text/markdown" if artifact == "md" else DOCX_MEDIA)


@router.post("/plan-designs/{job_id}/reviews", status_code=201)
def save_design_review(
    case_id: uuid.UUID, job_id: uuid.UUID, payload: ReviewRequest,
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    # Serialize decisions with concurrent reviews and case input replacement.
    locked = db.scalar(select(IntegrationCase.id).where(
        IntegrationCase.id == case_id, IntegrationCase.workspace_id == actor.workspace_id
    ).with_for_update())
    if not locked:
        raise NotFoundError("Integration case not found.")
    row, matrix, design, cap, files = _verified_design(case_id, job_id, actor, settings, db)
    latest = db.scalar(select(Job.id).where(
        Job.case_id == case_id, Job.job_type == "generate_plan", Job.status == "succeeded",
        Job.result_json["gap_matrix_id"].astext == str(row.id),
    ).order_by(Job.created_at.desc(), Job.id.desc()).limit(1))
    if latest != job_id:
        raise ConflictError("A newer design or plan exists. Reopen Plan Review.")
    previous = history(db, case_id, job_id, design.digest())
    revision = compile_revision(design, matrix, cap, files, payload, previous)
    saved = append_revision(db, case_id, job_id, actor.user_id, previous, revision)
    return JSONResponse(saved, status_code=201, headers={"Cache-Control": "private, no-store"})


@router.get("/plan-designs/{job_id}")
@router.get("/plan-designs/{job_id}/{artifact}")
def download_design_report(
    case_id: uuid.UUID,
    job_id: uuid.UUID,
    artifact: str | None = None,
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    row, matrix, design, _, _ = _verified_design(case_id, job_id, actor, settings, db)
    context = _report_context(row)
    if artifact is None:
        return JSONResponse(
            {**design_view(matrix, design), "review_notes": context.review_notes},
            headers={"Cache-Control": "private, no-store"}
        )
    if artifact not in FILES:
        raise NotFoundError("Unknown design report.")
    name, mime = FILES[artifact]
    data = render(artifact, context, matrix, design, row.version, str(job_id))
    return _download(data, name, mime)


@router.get("/plans/{version}/report.md")
@router.get("/plans/{version}/report.docx")
def download_plan_report(
    request: Request,
    case_id: uuid.UUID,
    version: Annotated[int, Path(ge=1)],
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    service = PlanningService(db, settings)
    case, plan, steps, approvals = service.get_plan(
        case_id=case_id, workspace_id=actor.workspace_id, version=version
    )
    selected = PlanApprovalService(db, settings).build_plan_response(
        case=case, plan=plan, steps=steps, approvals=approvals
    )
    row = db.get(GapMatrixRecord, plan.gap_matrix_id)
    if row is None or row.case_id != case_id or row.version != plan.gap_matrix_version:
        raise NotFoundError("The saved Gap Analysis for this plan was not found.")
    matrix = GapMatrix.model_validate(row.matrix_json)
    if request.url.path.endswith("/report.md"):
        return _download(
            plan_markdown(_report_context(row), selected, matrix),
            f"implementation-plan-v{version}.md", "text/markdown",
        )
    return _download(
        plan_report(_report_context(row), selected, matrix), f"implementation-plan-v{version}.docx"
    )


@router.post("/plans/{version}/submit", response_model=IntegrationPlanResponse)
def submit_plan_for_review(
    case_id: uuid.UUID,
    version: Annotated[int, Path(ge=1)],
    request: Request,
    payload: PlanSubmitRequest | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Submit the current valid IntegrationPlan for human review (`awaiting_approval`)."""
    clean_key = _optional_idempotency_key(idempotency_key)
    http_status, body, replayed = PlanApprovalService(db, settings).submit_for_review(
        case_id=case_id,
        workspace_id=actor.workspace_id,
        version=version,
        actor_id=actor.user_id,
        endpoint=request.url.path,
        note=payload.note if payload is not None else None,
        idempotency_key=clean_key,
    )
    headers = {"X-Idempotency-Replayed": "true" if replayed else "false"}
    return JSONResponse(status_code=http_status, content=body, headers=headers)


@router.post(
    "/plans/{version}/decisions",
    response_model=PlanApprovalResponse,
    status_code=status.HTTP_201_CREATED,
)
def record_plan_decision(
    case_id: uuid.UUID,
    version: Annotated[int, Path(ge=1)],
    payload: PlanDecisionRequest,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Verify upstream freshness & record an immutable PlanApproval ledger entry."""
    clean_key = _optional_idempotency_key(idempotency_key)
    http_status, body, replayed = PlanApprovalService(db, settings).record_decision(
        case_id=case_id,
        workspace_id=actor.workspace_id,
        version=version,
        actor_id=actor.user_id,
        decision=payload.decision,
        reason=payload.reason,
        step_comments=payload.step_comments,
        expected_plan_content_hash=payload.expected_plan_content_hash,
        endpoint=request.url.path,
        idempotency_key=clean_key,
    )
    headers = {"X-Idempotency-Replayed": "true" if replayed else "false"}
    return JSONResponse(status_code=http_status, content=body, headers=headers)


@router.get("/plans/{version}/decisions", response_model=PlanDecisionListResponse)
def list_plan_decisions(
    case_id: uuid.UUID,
    version: Annotated[int, Path(ge=1)],
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PlanDecisionListResponse:
    """Retrieve chronological immutable PlanApproval ledger records for a plan version."""
    approval_svc = PlanApprovalService(db, settings)
    case, plan, approvals = approval_svc.list_decisions(
        case_id=case_id,
        workspace_id=actor.workspace_id,
        version=version,
    )
    fresh, _ = approval_svc.check_plan_freshness(case=case, plan=plan)
    applicable = plan.status == "approved" and plan.is_current and fresh
    items = [
        approval_svc._to_approval_response(  # noqa: SLF001
            row,
            applicable=(
                applicable and row.decision == "approved" and row.plan_version == plan.version
            ),
        )
        for row in approvals
    ]
    return PlanDecisionListResponse(
        items=items,
        total=len(items),
        plan_version=plan.version,
        plan_status=plan.status,
        approval_applicable_to_current_inputs=applicable,
    )
