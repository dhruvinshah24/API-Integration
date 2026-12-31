"""Authentication and workspace membership lookups."""

from __future__ import annotations

import uuid
from typing import Literal, cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import UnauthorizedError
from app.core.security import create_access_token, dummy_verify_password, verify_password
from app.db.models.auth import User, Workspace, WorkspaceMember
from app.schemas.auth import WorkspaceMembershipSummary
from app.services.audit.service import AuditService


def development_identity(email: str, settings: Settings) -> bool:
    """Do not let a development seed become an actor in a promoted database."""
    from app.db.seed import _DEV_SEED_USERS

    return settings.app_env in {"production", "staging"} and any(
        email.strip().casefold() == account for account, _, _ in _DEV_SEED_USERS
    )


class AuthService:
    """Authenticate users and resolve their workspace memberships."""

    def __init__(self, db: Session) -> None:
        self._db = db
        self._audit = AuditService(db)

    def _record_login_failure(
        self,
        *,
        email: str,
        reason: str,
        user_id: uuid.UUID | None,
    ) -> None:
        self._audit.record_standalone_event(
            actor_type="user",
            actor_id=user_id,
            case_id=None,
            event_type="auth.login.failed",
            resource_type="user",
            resource_id=user_id,
            details={"email": email, "reason": reason},
        )

    def authenticate_user(
        self,
        *,
        email: str,
        password: str,
        settings: Settings,
    ) -> tuple[User, str, int]:
        """Verify email/password credentials, audit the outcome, and issue a Bearer JWT."""
        normalized_email = email.strip().lower()
        user = self._db.execute(
            select(User).where(User.email == normalized_email)
        ).scalar_one_or_none()

        if user is None or development_identity(user.email, settings):
            dummy_verify_password(password)
            self._record_login_failure(
                email=normalized_email,
                reason="invalid_credentials",
                user_id=None,
            )
            raise UnauthorizedError("Invalid email or password.")

        if not verify_password(password, user.hashed_password):
            self._record_login_failure(
                email=normalized_email,
                reason="invalid_credentials",
                user_id=user.id,
            )
            raise UnauthorizedError("Invalid email or password.")

        if not user.is_active:
            self._record_login_failure(
                email=normalized_email,
                reason="inactive_user",
                user_id=user.id,
            )
            raise UnauthorizedError("User account is inactive.")

        token, expires_in = create_access_token(
            user_id=user.id,
            email=user.email,
            settings=settings,
        )
        self._audit.record_standalone_event(
            actor_type="user",
            actor_id=user.id,
            case_id=None,
            event_type="auth.login.succeeded",
            resource_type="user",
            resource_id=user.id,
            details={"email": user.email},
        )
        return user, token, expires_in

    def get_active_user(self, user_id: uuid.UUID) -> User:
        """Return active User by ID or raise UnauthorizedError."""
        user = self._db.get(User, user_id)
        if user is None or not user.is_active:
            raise UnauthorizedError("User account not found or inactive.")
        return user

    def list_user_workspaces(self, user_id: uuid.UUID) -> list[WorkspaceMembershipSummary]:
        """Return all workspaces and roles accessible to the user."""
        rows = self._db.execute(
            select(WorkspaceMember, Workspace)
            .join(Workspace, Workspace.id == WorkspaceMember.workspace_id)
            .where(WorkspaceMember.user_id == user_id)
            .order_by(Workspace.name.asc())
        ).all()

        return [
            WorkspaceMembershipSummary(
                workspace_id=workspace.id,
                workspace_name=workspace.name,
                workspace_slug=workspace.slug,
                role=cast("Literal['admin', 'developer', 'viewer']", membership.role),
            )
            for membership, workspace in rows
        ]
