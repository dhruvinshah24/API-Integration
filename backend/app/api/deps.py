"""FastAPI authentication and workspace RBAC dependencies."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import Depends, Header
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.errors import ForbiddenError, UnauthorizedError, ValidationDomainError
from app.core.security import decode_access_token
from app.db.models.auth import User, WorkspaceMember
from app.db.session import get_db
from app.services.audit.service import AuditService
from app.services.auth.service import AuthService, development_identity

_BEARER_SCHEME = HTTPBearer(auto_error=False)


@dataclass(frozen=True, slots=True)
class ActorContext:
    """Authenticated user identity bound to an active workspace and role."""

    user_id: uuid.UUID
    email: str
    workspace_id: uuid.UUID
    role: str


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_BEARER_SCHEME),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> User:
    """Authenticate caller via Bearer JWT and load active User."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise UnauthorizedError("Missing or invalid Bearer token.")

    token_payload = decode_access_token(credentials.credentials, settings)
    user = AuthService(db).get_active_user(token_payload.user_id)
    if development_identity(user.email, settings):
        raise UnauthorizedError("User account unavailable.")
    return user


def get_current_actor(
    current_user: User = Depends(get_current_user),  # noqa: B008
    x_workspace_id: str | None = Header(default=None, alias="X-Workspace-Id"),
    db: Session = Depends(get_db),  # noqa: B008
) -> ActorContext:
    """Resolve active workspace membership and RBAC role for the authenticated user."""
    if x_workspace_id is not None:
        try:
            workspace_id = uuid.UUID(x_workspace_id.strip())
        except ValueError as exc:
            raise ValidationDomainError("Invalid UUID in X-Workspace-Id header.") from exc

        membership = db.execute(
            select(WorkspaceMember).where(
                WorkspaceMember.user_id == current_user.id,
                WorkspaceMember.workspace_id == workspace_id,
            )
        ).scalar_one_or_none()
        if membership is None:
            AuditService(db).record_standalone_event(
                actor_type="user",
                actor_id=current_user.id,
                case_id=None,
                event_type="auth.access.denied",
                resource_type="workspace",
                resource_id=workspace_id,
                details={"reason": "not_workspace_member"},
            )
            raise ForbiddenError("Caller is not a member of the requested workspace.")
    else:
        memberships = list(
            db.execute(
                select(WorkspaceMember)
                .where(WorkspaceMember.user_id == current_user.id)
                .limit(2)
            ).scalars()
        )
        if not memberships:
            raise ForbiddenError("Caller does not belong to any workspace.")
        if len(memberships) > 1:
            raise ValidationDomainError(
                "X-Workspace-Id header is required when belonging to multiple workspaces."
            )
        membership = memberships[0]

    return ActorContext(
        user_id=current_user.id,
        email=current_user.email,
        workspace_id=membership.workspace_id,
        role=membership.role,
    )


def require_workspace_role(*allowed_roles: str) -> Callable[..., ActorContext]:
    """Build a dependency asserting the caller holds one of allowed_roles."""

    def _dependency(
        actor: ActorContext = Depends(get_current_actor),  # noqa: B008
        db: Session = Depends(get_db),  # noqa: B008
    ) -> ActorContext:
        if actor.role not in allowed_roles:
            AuditService(db).record_standalone_event(
                actor_type="user",
                actor_id=actor.user_id,
                case_id=None,
                event_type="auth.access.denied",
                resource_type="workspace",
                resource_id=actor.workspace_id,
                details={
                    "reason": "insufficient_role",
                    "role": actor.role,
                    "required_roles": sorted(allowed_roles),
                },
            )
            raise ForbiddenError("Insufficient workspace role for this action.")
        return actor

    return _dependency


require_developer_or_admin = require_workspace_role("admin", "developer")
require_admin = require_workspace_role("admin")
