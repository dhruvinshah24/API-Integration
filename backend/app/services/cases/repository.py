"""SQLAlchemy repository for Integration Cases."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models.case import IntegrationCase


class IntegrationCaseRepository:
    """Data-access operations for IntegrationCase records."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def create(
        self,
        *,
        workspace_id: uuid.UUID,
        created_by: uuid.UUID,
        title: str,
        goal: str,
        constraints_json: dict[str, Any],
        repo_source_path: str | None,
    ) -> IntegrationCase:
        """Persist a new IntegrationCase in the active transaction."""
        case = IntegrationCase(
            workspace_id=workspace_id,
            created_by=created_by,
            title=title,
            goal=goal,
            constraints_json=constraints_json,
            repo_source_path=repo_source_path,
        )
        self._db.add(case)
        self._db.flush()
        return case

    def get_by_id_in_workspace(
        self,
        *,
        case_id: uuid.UUID,
        workspace_id: uuid.UUID,
    ) -> IntegrationCase | None:
        """Fetch an IntegrationCase scoped strictly to its workspace."""
        stmt = select(IntegrationCase).where(
            IntegrationCase.id == case_id,
            IntegrationCase.workspace_id == workspace_id,
        )
        return self._db.execute(stmt).scalar_one_or_none()

    def list_by_workspace(
        self,
        *,
        workspace_id: uuid.UUID,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[IntegrationCase], int]:
        """List IntegrationCases in a workspace with pagination and total count."""
        base_filter = [IntegrationCase.workspace_id == workspace_id]
        if status is not None:
            base_filter.append(IntegrationCase.status == status)

        total = int(
            self._db.execute(
                select(func.count()).select_from(IntegrationCase).where(*base_filter)
            ).scalar_one()
        )
        items = list(
            self._db.execute(
                select(IntegrationCase)
                .where(*base_filter)
                .order_by(IntegrationCase.created_at.desc(), IntegrationCase.id.desc())
                .limit(limit)
                .offset(offset)
            ).scalars()
        )
        return items, total
