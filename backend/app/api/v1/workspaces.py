"""Workspace listing API endpoint."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.db.models.auth import User
from app.db.session import get_db
from app.schemas.auth import WorkspaceMembershipSummary
from app.services.auth.service import AuthService

router = APIRouter(prefix="/workspaces", tags=["workspaces"])


@router.get("", response_model=list[WorkspaceMembershipSummary])
def list_workspaces(
    current_user: User = Depends(get_current_user),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[WorkspaceMembershipSummary]:
    """List workspaces and roles accessible to the authenticated user."""
    return AuthService(db).list_user_workspaces(current_user.id)
