"""Append-only audit logging service (INSERT and SELECT only)."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.logging import correlation_id_var, redact_dict
from app.db.models.audit import AuditEvent
from app.db.models.case import IntegrationCase

ActorType = Literal["user", "system", "worker"]


class AuditService:
    """Record and query immutable audit events.

    This service deliberately exposes no update or delete operations, matching
    the database-level append-only privileges of the runtime `iap_app` role.
    """

    def __init__(self, db: Session) -> None:
        self._db = db

    def record_event(
        self,
        *,
        actor_type: ActorType,
        event_type: str,
        resource_type: str,
        resource_id: str | uuid.UUID | None = None,
        case_id: uuid.UUID | None = None,
        actor_id: uuid.UUID | None = None,
        details: dict[str, Any] | None = None,
        correlation_id: str | None = None,
    ) -> AuditEvent:
        """Add an AuditEvent to the active DB transaction (caller commits)."""
        resolved_cid = correlation_id or correlation_id_var.get() or None
        sanitized_details = redact_dict(details) if details else {}
        event = AuditEvent(
            case_id=case_id,
            actor_id=actor_id,
            actor_type=actor_type,
            event_type=event_type,
            resource_type=resource_type,
            resource_id=str(resource_id) if resource_id is not None else None,
            details_json=sanitized_details,
            correlation_id=resolved_cid,
        )
        self._db.add(event)
        self._db.flush()
        return event

    def record_standalone_event(
        self,
        *,
        actor_type: ActorType,
        event_type: str,
        resource_type: str,
        resource_id: str | uuid.UUID | None = None,
        case_id: uuid.UUID | None = None,
        actor_id: uuid.UUID | None = None,
        details: dict[str, Any] | None = None,
        correlation_id: str | None = None,
    ) -> AuditEvent:
        """Persist and commit a standalone audit event (e.g., for 409 conflicts)."""
        try:
            event = self.record_event(
                actor_type=actor_type,
                event_type=event_type,
                resource_type=resource_type,
                resource_id=resource_id,
                case_id=case_id,
                actor_id=actor_id,
                details=details,
                correlation_id=correlation_id,
            )
            self._db.commit()
            self._db.refresh(event)
            return event
        except Exception:
            self._db.rollback()
            raise

    def list_case_events(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[AuditEvent], int]:
        """List audit events for a workspace-scoped Integration Case."""
        base_stmt = (
            select(AuditEvent)
            .join(IntegrationCase, IntegrationCase.id == AuditEvent.case_id)
            .where(
                AuditEvent.case_id == case_id,
                IntegrationCase.workspace_id == workspace_id,
            )
        )
        total = int(
            self._db.execute(
                select(func.count())
                .select_from(AuditEvent)
                .join(IntegrationCase, IntegrationCase.id == AuditEvent.case_id)
                .where(
                    AuditEvent.case_id == case_id,
                    IntegrationCase.workspace_id == workspace_id,
                )
            ).scalar_one()
        )
        items = list(
            self._db.execute(
                base_stmt.order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
                .limit(limit)
                .offset(offset)
            ).scalars()
        )
        return items, total
