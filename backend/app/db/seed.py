"""Development-only database seed script (refuses execution outside APP_ENV=development)."""

from __future__ import annotations

import os
import sys

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.security import hash_password
from app.db.models.auth import User, Workspace, WorkspaceMember
from app.db.session import create_db_engine, create_session_factory

_DEV_SEED_USERS: tuple[tuple[str, str, str], ...] = (
    ("admin@local.dev", "Local Admin", "admin"),
    ("dev@local.dev", "Local Developer", "developer"),
    ("viewer@local.dev", "Local Viewer", "viewer"),
)


def seed_dev_data(session: Session, settings: Settings, *, password: str | None = None) -> None:
    """Seed development-only workspace and RBAC users.

    Raises RuntimeError immediately if APP_ENV is not 'development'.
    """
    if settings.app_env != "development":
        raise RuntimeError(
            f"Refusing to run dev seed script in APP_ENV={settings.app_env!r}. "
            "Dev seeding is strictly allowed only in 'development'."
        )

    dev_password = password or os.environ.get("DEV_SEED_PASSWORD") or "DevOnlyPass!123"
    seeded_users: dict[str, User] = {}

    for email, full_name, _role in _DEV_SEED_USERS:
        existing = session.execute(select(User).where(User.email == email)).scalar_one_or_none()
        if existing is None:
            existing = User(
                email=email,
                hashed_password=hash_password(dev_password),
                full_name=full_name,
                is_active=True,
            )
            session.add(existing)
            session.flush()
        seeded_users[email] = existing

    admin_user = seeded_users["admin@local.dev"]
    workspace = session.execute(
        select(Workspace).where(Workspace.slug == "dev-workspace")
    ).scalar_one_or_none()
    if workspace is None:
        workspace = Workspace(
            name="Development Workspace",
            slug="dev-workspace",
            owner_id=admin_user.id,
        )
        session.add(workspace)
        session.flush()

    for email, _full_name, role in _DEV_SEED_USERS:
        user = seeded_users[email]
        membership = session.execute(
            select(WorkspaceMember).where(
                WorkspaceMember.workspace_id == workspace.id,
                WorkspaceMember.user_id == user.id,
            )
        ).scalar_one_or_none()
        if membership is None:
            session.add(WorkspaceMember(workspace_id=workspace.id, user_id=user.id, role=role))

    session.commit()


def main() -> int:
    """CLI entrypoint for `python -m app.db.seed`."""
    settings = get_settings()
    if settings.app_env != "development":
        print(
            f"ERROR: Refusing to seed database when APP_ENV={settings.app_env!r}.",
            file=sys.stderr,
        )
        return 1

    engine = create_db_engine(settings.database_url)
    factory = create_session_factory(engine)
    try:
        with factory() as session:
            seed_dev_data(session, settings)
    finally:
        engine.dispose()

    print("Development seed completed: workspace 'dev-workspace' ready.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
