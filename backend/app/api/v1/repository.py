"""PHP repository ZIP archive upload and listing API endpoints."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, File, Header, Query, Request, Response, UploadFile, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.deps import ActorContext, get_current_actor, require_developer_or_admin
from app.core.config import Settings, get_settings
from app.core.errors import ValidationDomainError
from app.db.session import get_db
from app.schemas.capability_map import AnalyseRepoRequest, CapabilityMapResponse
from app.schemas.job import JobResponse
from app.schemas.repository import (
    RepositoryFolderLimits,
    RepositoryLinkRequest,
    RepositoryListResponse,
    RepositorySourceResponse,
)
from app.services.repository import RepositoryService
from app.services.repository.folder_upload import folder_limits, stage_folder_upload

router = APIRouter(prefix="/integrations/{case_id}", tags=["repository"])


@router.get("/repository/folder/limits")
def get_folder_upload_limits(
    case_id: uuid.UUID,
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> RepositoryFolderLimits:
    RepositoryService(db, settings).check_folder_upload(
        case_id=case_id, workspace_id=actor.workspace_id
    )
    return folder_limits(settings)


@router.post("/repository/folder", response_model=RepositorySourceResponse, status_code=201)
async def upload_repository_folder(
    case_id: uuid.UUID,
    request: Request,
    response: Response,
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> RepositorySourceResponse:
    service = RepositoryService(db, settings)
    await run_in_threadpool(
        service.check_folder_upload, case_id=case_id, workspace_id=actor.workspace_id
    )
    async with stage_folder_upload(
        settings, actor.workspace_id, request.headers.get("content-type", ""), request.stream()
    ) as (folder, archive):

        def ingest() -> tuple[RepositorySourceResponse, bool]:
            with archive.open("rb") as stream:
                repo, duplicate = service.upload_repository_zip(
                    case_id=case_id,
                    workspace_id=actor.workspace_id,
                    actor_id=actor.user_id,
                    filename=f"{folder}.zip",
                    stream=stream,
                    origin_kind="folder_upload",
                    retrieval_metadata={"provider": "local_folder", "folder_name": folder},
                )
            return RepositorySourceResponse.model_validate(repo), duplicate

        result, duplicate = await run_in_threadpool(ingest)
    response.headers["X-Repository-Deduplicated"] = str(duplicate).lower()
    return result


@router.post(
    "/repository",
    response_model=RepositorySourceResponse,
    status_code=status.HTTP_201_CREATED,
)
def upload_repository_archive(
    case_id: uuid.UUID,
    response: Response,
    file: UploadFile = File(...),  # noqa: B008
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> RepositorySourceResponse:
    """Upload, validate, deduplicate, and store a target PHP repository ZIP archive."""
    repo, deduplicated = RepositoryService(db, settings).upload_repository_zip(
        case_id=case_id,
        workspace_id=actor.workspace_id,
        actor_id=actor.user_id,
        filename=file.filename,
        stream=file.file,
    )
    response.headers["X-Repository-Deduplicated"] = "true" if deduplicated else "false"
    return RepositorySourceResponse.model_validate(repo)


@router.post("/repository/link", response_model=RepositorySourceResponse, status_code=201)
def retrieve_repository_archive(
    case_id: uuid.UUID,
    payload: RepositoryLinkRequest,
    response: Response,
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> RepositorySourceResponse:
    repo, duplicate = RepositoryService(db, settings).retrieve_repository(
        case_id=case_id, workspace_id=actor.workspace_id, actor_id=actor.user_id, url=payload.url
    )
    response.headers["X-Repository-Deduplicated"] = str(duplicate).lower()
    return RepositorySourceResponse.model_validate(repo)


@router.get("/repository", response_model=RepositoryListResponse)
def list_repository_archives(
    case_id: uuid.UUID,
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> RepositoryListResponse:
    """List uploaded PHP repository snapshots for the Integration Case."""
    repos = RepositoryService(db, settings).list_repositories(
        case_id=case_id,
        workspace_id=actor.workspace_id,
    )
    return RepositoryListResponse(
        repositories=[RepositorySourceResponse.model_validate(r) for r in repos],
        total=len(repos),
    )


@router.post(
    "/analyse-repo",
    response_model=JobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def analyse_repository(
    case_id: uuid.UUID,
    request: Request,
    payload: AnalyseRepoRequest | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Enqueue an idempotent background job to run PHP AST analysis and build CapabilityMap."""
    if not idempotency_key or not idempotency_key.strip():
        raise ValidationDomainError("Idempotency-Key header is required.")
    clean_key = idempotency_key.strip()
    if len(clean_key) > 255:
        raise ValidationDomainError("Idempotency-Key must not exceed 255 characters.")

    http_status, body, replayed = RepositoryService(db, settings).enqueue_analyse_repo(
        case_id=case_id,
        workspace_id=actor.workspace_id,
        actor_id=actor.user_id,
        endpoint=request.url.path,
        idempotency_key=clean_key,
        max_attempts=payload.max_attempts if payload is not None else 3,
    )
    headers = {"X-Idempotency-Replayed": "true" if replayed else "false"}
    return JSONResponse(status_code=http_status, content=body, headers=headers)


@router.get("/capability-map", response_model=CapabilityMapResponse)
def get_capability_map(
    case_id: uuid.UUID,
    version: Annotated[int | None, Query(ge=1)] = None,
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> CapabilityMapResponse:
    """Retrieve the latest or specific versioned PHP CapabilityMap for an Integration Case."""
    record = RepositoryService(db, settings).get_capability_map(
        case_id=case_id,
        workspace_id=actor.workspace_id,
        version=version,
    )
    return CapabilityMapResponse.model_validate(record)
