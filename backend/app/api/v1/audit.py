"""Audit event query endpoint (read-only)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import ActorContext, get_current_actor
from app.db.session import get_db
from app.schemas.job import AuditEventListResponse, AuditEventResponse
from app.services.audit.service import AuditService
from app.services.cases.service import IntegrationCaseService

router = APIRouter(prefix="/integrations/{case_id}/audit", tags=["audit"])


@router.get("", response_model=AuditEventListResponse)
def list_case_audit_events(
    case_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    actor: ActorContext = Depends(get_current_actor),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> AuditEventListResponse:
    """List immutable audit events for an Integration Case in the caller's workspace."""
    IntegrationCaseService(db).get_case(case_id=case_id, workspace_id=actor.workspace_id)
    items, total = AuditService(db).list_case_events(
        case_id=case_id,
        workspace_id=actor.workspace_id,
        limit=limit,
        offset=offset,
    )
    return AuditEventListResponse(
        items=[AuditEventResponse.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )
