"""Documentation upload, inspection, analysis dispatch, and ServiceSpec retrieval APIs."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, File, Header, Query, Request, Response, UploadFile, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.api.deps import ActorContext, get_current_actor, require_developer_or_admin
from app.core.config import Settings, get_settings
from app.core.errors import ValidationDomainError
from app.db.session import get_db
from app.schemas.documentation import (
    AnalyseDocsRequest,
    DocumentationListResponse,
    DocumentationSectionResponse,
    DocumentationSourceResponse,
    DocumentationUrlRequest,
    ServiceSpecificationResponse,
)
from app.schemas.job import JobResponse
from app.services.ingestion.service import DocumentationService

router = APIRouter(prefix="/integrations/{case_id}", tags=["documentation"])


@router.post(
    "/documentation",
    response_model=DocumentationSourceResponse,
    status_code=status.HTTP_201_CREATED,
)
def upload_documentation_source(
    case_id: uuid.UUID,
    response: Response,
    file: UploadFile = File(...),  # noqa: B008
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> DocumentationSourceResponse:
    """Upload and validate OpenAPI, Postman, PDF, Markdown, or HTML documentation."""
    source, deduplicated = DocumentationService(db, settings).upload_document(
        case_id=case_id,
        workspace_id=actor.workspace_id,
        actor_id=actor.user_id,
        filename=file.filename,
        stream=file.file,
    )
    response.headers["X-Document-Deduplicated"] = "true" if deduplicated else "false"
    return DocumentationSourceResponse.model_validate(source)


@router.post(
    "/documentation/url",
    response_model=DocumentationSourceResponse,
    status_code=status.HTTP_201_CREATED,
)
def fetch_documentation_from_url(
    case_id: uuid.UUID,
    payload: DocumentationUrlRequest,
    response: Response,
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> DocumentationSourceResponse:
    """Safely fetch public HTTPS documentation URL with anti-SSRF validation and store it."""
    source, deduplicated = DocumentationService(db, settings).ingest_documentation_url(
        case_id=case_id,
        workspace_id=actor.workspace_id,
        actor_id=actor.user_id,
        url=payload.url,
    )
    response.headers["X-Document-Deduplicated"] = "true" if deduplicated else "false"
    return DocumentationSourceResponse.model_validate(source)


@router.get("/documentation", response_model=DocumentationListResponse)
def list_documentation_sources(
    case_id: uuid.UUID,
    q: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> DocumentationListResponse:
    """List uploaded sources and parsed sections (supports PostgreSQL FTS via `?q=`)."""
    sources, sections, total_sections = DocumentationService(db, settings).list_documentation(
        case_id=case_id,
        workspace_id=actor.workspace_id,
        search_query=q,
        limit=limit,
        offset=offset,
    )
    return DocumentationListResponse(
        sources=[DocumentationSourceResponse.model_validate(src) for src in sources],
        sections=[DocumentationSectionResponse.model_validate(sec) for sec in sections],
        total_sections=total_sections,
    )


@router.post(
    "/analyse-docs",
    response_model=JobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def analyse_documentation(
    case_id: uuid.UUID,
    request: Request,
    payload: AnalyseDocsRequest | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Enqueue an idempotent background job to parse docs and build ServiceSpec."""
    if not idempotency_key or not idempotency_key.strip():
        raise ValidationDomainError("Idempotency-Key header is required.")
    clean_key = idempotency_key.strip()
    if len(clean_key) > 255:
        raise ValidationDomainError("Idempotency-Key must not exceed 255 characters.")

    http_status, body, replayed = DocumentationService(db, settings).enqueue_analyse_docs(
        case_id=case_id,
        workspace_id=actor.workspace_id,
        actor_id=actor.user_id,
        endpoint=request.url.path,
        idempotency_key=clean_key,
        max_attempts=payload.max_attempts if payload is not None else 3,
    )
    headers = {"X-Idempotency-Replayed": "true" if replayed else "false"}
    return JSONResponse(status_code=http_status, content=body, headers=headers)


@router.get("/service-spec", response_model=ServiceSpecificationResponse)
def get_service_specification(
    case_id: uuid.UUID,
    version: Annotated[int | None, Query(ge=1)] = None,
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ServiceSpecificationResponse:
    """Retrieve the latest or specific versioned ServiceSpec for an Integration Case."""
    spec = DocumentationService(db, settings).get_service_spec(
        case_id=case_id,
        workspace_id=actor.workspace_id,
        version=version,
    )
    return ServiceSpecificationResponse.model_validate(spec)
