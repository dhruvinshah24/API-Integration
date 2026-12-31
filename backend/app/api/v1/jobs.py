"""Job creation (with Idempotency-Key), retrieval, listing, cancel, and retry APIs."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.api.deps import ActorContext, get_current_actor, require_developer_or_admin
from app.core.errors import ValidationDomainError
from app.db.session import get_db
from app.schemas.job import (
    JobCreateRequest,
    JobListResponse,
    JobResponse,
    JobStatus,
    JobType,
)
from app.services.jobs.service import JobService

router = APIRouter(tags=["jobs"])


@router.post(
    "/integrations/{case_id}/jobs",
    response_model=JobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_case_job(
    case_id: uuid.UUID,
    payload: JobCreateRequest,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Enqueue an asynchronous job with mandatory Idempotency-Key protection."""
    if not idempotency_key or not idempotency_key.strip():
        raise ValidationDomainError("Idempotency-Key header is required.")
    clean_key = idempotency_key.strip()
    if len(clean_key) > 255:
        raise ValidationDomainError("Idempotency-Key must not exceed 255 characters.")

    service = JobService(db)
    http_status, body, replayed = service.create_job_idempotent(
        case_id=case_id,
        workspace_id=actor.workspace_id,
        actor_id=actor.user_id,
        endpoint=request.url.path,
        idempotency_key=clean_key,
        payload=payload,
    )
    headers = {"X-Idempotency-Replayed": "true" if replayed else "false"}
    return JSONResponse(status_code=http_status, content=body, headers=headers)


@router.get("/jobs", response_model=JobListResponse)
def list_jobs(
    case_id: Annotated[uuid.UUID | None, Query()] = None,
    status_filter: Annotated[JobStatus | None, Query(alias="status")] = None,
    job_type: Annotated[JobType | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> JobListResponse:
    """List jobs within the caller's workspace."""
    service = JobService(db)
    items, total = service.list_jobs(
        workspace_id=actor.workspace_id,
        case_id=case_id,
        status=status_filter,
        job_type=job_type,
        limit=limit,
        offset=offset,
    )
    return JobListResponse(
        items=[JobResponse.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/jobs/{job_id}", response_model=JobResponse)
def get_job(
    job_id: uuid.UUID,
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> JobResponse:
    """Retrieve a single job within the caller's workspace."""
    job = JobService(db).get_job(job_id=job_id, workspace_id=actor.workspace_id)
    return JobResponse.model_validate(job)


@router.post("/jobs/{job_id}/cancel", response_model=JobResponse)
def cancel_job(
    job_id: uuid.UUID,
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> JobResponse:
    """Safely cancel a queued job (rejects running or terminal jobs)."""
    job = JobService(db).cancel_job(
        job_id=job_id,
        workspace_id=actor.workspace_id,
        actor_id=actor.user_id,
    )
    return JobResponse.model_validate(job)


@router.post("/jobs/{job_id}/retry", response_model=JobResponse)
def retry_job(
    job_id: uuid.UUID,
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> JobResponse:
    """Retry a failed job if attempts remain below max_attempts."""
    job = JobService(db).retry_job(
        job_id=job_id,
        workspace_id=actor.workspace_id,
        actor_id=actor.user_id,
    )
    return JobResponse.model_validate(job)
