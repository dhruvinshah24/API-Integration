"""Integration Case CRUD API endpoints."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import String, cast, select
from sqlalchemy.orm import Session

from app.api.deps import ActorContext, get_current_actor, require_developer_or_admin
from app.db.models.job import Job
from app.db.models.planning import GapMatrixRecord
from app.db.session import get_db
from app.schemas.integration_case import (
    IntegrationCaseCreate,
    IntegrationCaseListResponse,
    IntegrationCaseResponse,
    IntegrationCaseUpdate,
)
from app.services.cases.service import IntegrationCaseService

router = APIRouter(prefix="/integrations", tags=["integrations"])


@router.post(
    "",
    response_model=IntegrationCaseResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_integration_case(
    payload: IntegrationCaseCreate,
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> IntegrationCaseResponse:
    """Create a new Integration Case in the caller's workspace."""
    service = IntegrationCaseService(db)
    case = service.create_case(
        workspace_id=actor.workspace_id,
        actor_id=actor.user_id,
        payload=payload,
    )
    return IntegrationCaseResponse.model_validate(case)


@router.get("", response_model=IntegrationCaseListResponse)
def list_integration_cases(
    status_filter: str | None = Query(default=None, alias="status", max_length=64),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> IntegrationCaseListResponse:
    """List Integration Cases in the caller's workspace with pagination."""
    service = IntegrationCaseService(db)
    items, total = service.list_cases(
        workspace_id=actor.workspace_id,
        status=status_filter,
        limit=limit,
        offset=offset,
    )
    results = {item.id: IntegrationCaseResponse.model_validate(item) for item in items}
    # Only expose design summaries for this workspace page and its current validated inputs.
    gap = GapMatrixRecord
    meta = Job.result_json
    if results:
        query = (
            select(Job.case_id, Job.id, Job.finished_at, meta["provider_title"].as_string(),
                   meta["target_repository"].as_string(), meta["design"]["objective"].as_string())
            .join(gap, gap.case_id == Job.case_id)
            .where(Job.case_id.in_(results.keys()), Job.job_type == "generate_plan",
                   Job.status == "succeeded", meta["status"].as_string() == "design_only",
                   gap.is_current, gap.analysis_status == "valid",
                   meta["gap_matrix_id"].as_string() == cast(gap.id, String),
                   meta["gap_input_fingerprint"].as_string() == gap.input_fingerprint)
            .distinct(Job.case_id).order_by(Job.case_id, Job.created_at.desc())
        )
        for record in db.execute(query):
            cid, job, finished, provider, repo, goal = record._tuple()
            if finished and goal == " ".join(results[cid].goal.split())[:500]:
                results[cid].design_summary = {
                    "provider": provider or "ServiceSpec", "repository": repo or "Repository",
                    "job": str(job), "finished": finished.isoformat(),
                }
    return IntegrationCaseListResponse(
        items=list(results.values()),
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{case_id}", response_model=IntegrationCaseResponse)
def get_integration_case(
    case_id: uuid.UUID,
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> IntegrationCaseResponse:
    """Retrieve a single Integration Case by ID within the caller's workspace."""
    service = IntegrationCaseService(db)
    case = service.get_case(case_id=case_id, workspace_id=actor.workspace_id)
    return IntegrationCaseResponse.model_validate(case)


@router.patch("/{case_id}", response_model=IntegrationCaseResponse)
def update_integration_case(
    case_id: uuid.UUID,
    payload: IntegrationCaseUpdate,
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> IntegrationCaseResponse:
    """Update permitted mutable fields on an Integration Case."""
    service = IntegrationCaseService(db)
    case = service.update_case(
        case_id=case_id,
        workspace_id=actor.workspace_id,
        actor_id=actor.user_id,
        payload=payload,
    )
    return IntegrationCaseResponse.model_validate(case)
