"""Business logic and transaction boundaries for Integration Cases."""

from __future__ import annotations

import logging
import uuid

from sqlalchemy.orm import Session

from app.core.errors import NotFoundError
from app.db.models.case import IntegrationCase
from app.schemas.integration_case import IntegrationCaseCreate, IntegrationCaseUpdate
from app.services.audit.service import AuditService
from app.services.cases.repository import IntegrationCaseRepository

logger = logging.getLogger(__name__)


class IntegrationCaseService:
    """Service orchestrating Integration Case CRUD and DB transactions."""

    def __init__(self, db: Session) -> None:
        self._db = db
        self._repo = IntegrationCaseRepository(db)
        self._audit = AuditService(db)

    def create_case(
        self,
        *,
        workspace_id: uuid.UUID,
        actor_id: uuid.UUID,
        payload: IntegrationCaseCreate,
    ) -> IntegrationCase:
        """Create a new Integration Case inside an explicit DB transaction."""
        try:
            case = self._repo.create(
                workspace_id=workspace_id,
                created_by=actor_id,
                title=payload.title,
                goal=payload.goal,
                constraints_json=payload.constraints_json,
                repo_source_path=payload.repo_source_path,
            )
            self._audit.record_event(
                actor_type="user",
                actor_id=actor_id,
                case_id=case.id,
                event_type="case.created",
                resource_type="integration_case",
                resource_id=case.id,
                details={"title": case.title, "status": case.status},
            )
            self._db.commit()
            self._db.refresh(case)
        except Exception:
            self._db.rollback()
            raise

        logger.info(
            "Integration case created",
            extra={
                "extra_fields": {
                    "case_id": str(case.id),
                    "workspace_id": str(workspace_id),
                    "actor_id": str(actor_id),
                }
            },
        )
        return case

    def get_case(self, *, case_id: uuid.UUID, workspace_id: uuid.UUID) -> IntegrationCase:
        """Retrieve a single Integration Case or raise NotFoundError."""
        case = self._repo.get_by_id_in_workspace(case_id=case_id, workspace_id=workspace_id)
        if case is None:
            raise NotFoundError(f"Integration case '{case_id}' was not found.")
        return case

    def list_cases(
        self,
        *,
        workspace_id: uuid.UUID,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[IntegrationCase], int]:
        """List Integration Cases within a workspace."""
        return self._repo.list_by_workspace(
            workspace_id=workspace_id,
            status=status,
            limit=limit,
            offset=offset,
        )

    def update_case(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
        actor_id: uuid.UUID,
        payload: IntegrationCaseUpdate,
    ) -> IntegrationCase:
        """Update permitted mutable fields of an Integration Case."""
        case = self.get_case(case_id=case_id, workspace_id=workspace_id)
        updates = payload.model_dump(exclude_unset=True)
        if not updates:
            return case

        try:
            for field_name, field_value in updates.items():
                setattr(case, field_name, field_value)
            self._audit.record_event(
                actor_type="user",
                actor_id=actor_id,
                case_id=case.id,
                event_type="case.updated",
                resource_type="integration_case",
                resource_id=case.id,
                details={"updated_fields": sorted(updates.keys())},
            )
            self._db.commit()
            self._db.refresh(case)
        except Exception:
            self._db.rollback()
            raise

        logger.info(
            "Integration case updated",
            extra={
                "extra_fields": {
                    "case_id": str(case.id),
                    "workspace_id": str(workspace_id),
                    "actor_id": str(actor_id),
                    "updated_fields": sorted(updates.keys()),
                }
            },
        )
        return case
