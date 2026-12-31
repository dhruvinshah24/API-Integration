"""Workspace-scoped Phase 5.1 preflight and authorization."""

from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.api.deps import ActorContext, get_current_actor, require_developer_or_admin
from app.core.config import Settings, get_settings
from app.core.errors import ConflictError, ValidationDomainError
from app.db.session import get_db
from app.schemas.execution import (
    ExecutionPreflightResponse,
    ExecutionProgress,
    ExecutionRequest,
    ExecutionResponse,
)
from app.schemas.execution_delivery import (
    DeliveryResponse,
    ExecutionCloseoutRequest,
    ExecutionDecisionRequest,
    ExecutionDecisionResponse,
    LocalUpdateResponse,
)
from app.schemas.execution_validation import ExecutionValidationResult
from app.schemas.structured_patch import MAX_PATCH_BYTES, PatchResult, StructuredPatchRequest
from app.services.execution import ExecutionService, PreflightError
from app.services.execution_git import ExecutionGit
from app.services.execution_progress import read_execution_progress
from app.services.execution_review import ExecutionReviewService
from app.services.execution_steps import apply_execution_step
from app.services.execution_validation import validate_execution_step
from app.services.execution_workspace import execution_parent
from app.services.local_delivery import build_local_update
from app.services.storage.service import StorageService

router = APIRouter(prefix="/integrations/{case_id}/executions", tags=["execution"])


@router.get("/{run_id}/local-update")
def get_local_update(
    case_id: UUID,
    run_id: UUID,
    response: Response,
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> LocalUpdateResponse:
    service = ExecutionReviewService(db, settings, actor.workspace_id, case_id, run_id)
    delivery = service.delivery()
    decision = service.decision()
    if (
        decision.decision != "accepted"
        or decision.expected_diff_sha256 != delivery.diff_sha256
        or decision.execution_binding_digest != delivery.execution_binding_digest
    ):
        raise ConflictError("Only the accepted delivery is available for a local update.")
    storage = StorageService(settings.storage_root)
    root = execution_parent(storage, actor.workspace_id) / str(run_id) / "git"
    if root.resolve() != root or not root.is_dir():
        raise ConflictError("The Git workspace for this delivery is no longer available.")
    response.headers["Cache-Control"] = "private, no-store"
    return build_local_update(delivery, ExecutionGit(root))


@router.post("/{run_id}/delivery")
def prepare_delivery(
    case_id: UUID,
    run_id: UUID,
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> DeliveryResponse:
    service = ExecutionReviewService(db, settings, actor.workspace_id, case_id, run_id)
    return DeliveryResponse.model_validate(service.prepare(actor.user_id))


@router.get("/{run_id}/delivery")
def get_delivery(
    case_id: UUID,
    run_id: UUID,
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> DeliveryResponse:
    return DeliveryResponse.model_validate(
        ExecutionReviewService(db, settings, actor.workspace_id, case_id, run_id).delivery()
    )


@router.get("/{run_id}/artifacts/{name}", response_class=Response)
def download_execution_artifact(
    case_id: UUID,
    run_id: UUID,
    name: str,
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> Response:
    service = ExecutionReviewService(db, settings, actor.workspace_id, case_id, run_id)
    content, media_type, digest = service.artifact(name)
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "ETag": f'"{digest}"',
        },
    )


@router.post("/{run_id}/decisions", status_code=201)
def record_execution_decision(
    case_id: UUID,
    run_id: UUID,
    body: ExecutionDecisionRequest,
    response: Response,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=255),
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> ExecutionDecisionResponse:
    service = ExecutionReviewService(db, settings, actor.workspace_id, case_id, run_id)
    decision, replayed = service.decide(actor.user_id, idempotency_key, body)
    response.headers["Idempotency-Replayed"] = "true" if replayed else "false"
    return ExecutionDecisionResponse.model_validate(decision)


@router.post("/{run_id}/closeout", status_code=201)
def close_execution(
    case_id: UUID,
    run_id: UUID,
    body: ExecutionCloseoutRequest,
    response: Response,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=255),
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> ExecutionDecisionResponse:
    service = ExecutionReviewService(db, settings, actor.workspace_id, case_id, run_id)
    decision, replayed = service.closeout(actor.user_id, idempotency_key, body)
    response.headers["Idempotency-Replayed"] = "true" if replayed else "false"
    return ExecutionDecisionResponse.model_validate(decision)


@router.get("/{run_id}/decisions")
def get_execution_decision(
    case_id: UUID,
    run_id: UUID,
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> ExecutionDecisionResponse:
    return ExecutionDecisionResponse.model_validate(
        ExecutionReviewService(db, settings, actor.workspace_id, case_id, run_id).decision()
    )


@router.post("/{run_id}/steps/{step_id}/validate")
def validate_approved_step(
    case_id: UUID,
    run_id: UUID,
    step_id: str,
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> ExecutionValidationResult:
    return validate_execution_step(
        db,
        settings,
        workspace_id=actor.workspace_id,
        case_id=case_id,
        run_id=run_id,
        actor_id=actor.user_id,
        step_id=step_id,
    )


async def _read_structured_patch(request: Request) -> StructuredPatchRequest:
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_PATCH_BYTES:
            raise ValidationDomainError("Structured patch request exceeds the byte limit.")
        data.extend(chunk)
    try:
        return StructuredPatchRequest.model_validate_json(data)
    except ValidationError as exc:
        raise ValidationDomainError("Invalid structured patch request.") from exc


@router.post("/{run_id}/steps/{step_id}/patch")
def apply_approved_step(
    case_id: UUID,
    run_id: UUID,
    step_id: str,
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    body: StructuredPatchRequest = Depends(_read_structured_patch),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> PatchResult:
    return apply_execution_step(
        db,
        settings,
        workspace_id=actor.workspace_id,
        case_id=case_id,
        run_id=run_id,
        actor_id=actor.user_id,
        step_id=step_id,
        request=body,
    )


@router.post("/preflight")
def check_execution_preflight(
    case_id: UUID,
    body: ExecutionRequest,
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> ExecutionPreflightResponse:
    try:
        ExecutionService(db, settings).preflight(
            actor.workspace_id,
            case_id,
            body.plan_version,
            expected_approval_digest=body.expected_approval_digest,
        )
    except PreflightError as exc:
        return ExecutionPreflightResponse(
            ready=False, error_code=exc.error_code, detail=exc.message
        )
    return ExecutionPreflightResponse(ready=True)


@router.post("", status_code=201)
def authorize_execution(
    case_id: UUID,
    body: ExecutionRequest,
    response: Response,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=255),
    actor: ActorContext = Depends(require_developer_or_admin),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> ExecutionResponse:
    key = idempotency_key.strip()
    if not key:
        raise ValidationDomainError("Idempotency-Key must not be blank.")
    run, replayed = ExecutionService(db, settings).authorize(
        workspace_id=actor.workspace_id,
        case_id=case_id,
        actor_id=actor.user_id,
        version=body.plan_version,
        key=key,
        expected_approval_digest=body.expected_approval_digest,
    )
    response.headers["Idempotency-Replayed"] = "true" if replayed else "false"
    return ExecutionResponse.model_validate(run)


@router.get("")
def list_executions(
    case_id: UUID,
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> list[ExecutionResponse]:
    return [
        ExecutionResponse.model_validate(run)
        for run in ExecutionService(db, settings).list_runs(actor.workspace_id, case_id)
    ]


@router.get("/{run_id}/progress")
def get_execution_progress(
    case_id: UUID,
    run_id: UUID,
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> ExecutionProgress:
    return read_execution_progress(db, settings, actor.workspace_id, case_id, run_id)


@router.get("/{run_id}")
def get_execution(
    case_id: UUID,
    run_id: UUID,
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> ExecutionResponse:
    return ExecutionResponse.model_validate(
        ExecutionService(db, settings).get(actor.workspace_id, case_id, run_id)
    )
