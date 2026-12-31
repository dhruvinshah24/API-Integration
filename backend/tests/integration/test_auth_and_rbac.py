"""Integration tests for email/password login, JWT auth, and workspace RBAC matrix."""

from __future__ import annotations

import os
import uuid
from collections.abc import Generator
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.core.config import Settings, get_settings
from app.core.security import hash_password
from app.db.models import User, Workspace, WorkspaceMember
from app.db.seed import seed_dev_data
from app.db.session import create_db_engine, create_session_factory, get_db
from app.main import create_app

pytestmark = pytest.mark.integration

_BACKEND_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def migrated_auth_db_url() -> Generator[str, None, None]:
    """Ensure isolated iap_test_db is migrated for auth/RBAC tests."""
    settings = get_settings()
    migration_url = settings.test_migration_database_url
    assert "iap_test_db" in migration_url
    cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    os.environ["ALEMBIC_DATABASE_URL"] = migration_url
    command.upgrade(cfg, "head")
    try:
        yield settings.test_database_url
    finally:
        os.environ.pop("ALEMBIC_DATABASE_URL", None)


@pytest.fixture()
def auth_engines(migrated_auth_db_url: str) -> Generator[tuple[Engine, Engine], None, None]:
    """Provide runtime app engine and cleanup migrator engine on iap_test_db."""
    app_engine = create_db_engine(migrated_auth_db_url)
    migrator_engine = create_db_engine(get_settings().test_migration_database_url)
    try:
        yield app_engine, migrator_engine
    finally:
        app_engine.dispose()
        migrator_engine.dispose()
        with create_db_engine(get_settings().test_migration_database_url).begin() as conn:
            conn.execute(
                text(
                    "TRUNCATE TABLE audit_events, idempotency_keys, jobs, "
                    "integration_cases, workspace_members, workspaces, users CASCADE"
                )
            )


@pytest.fixture()
def rbac_world(auth_engines: tuple[Engine, Engine]) -> dict[str, object]:
    """Seed admin, developer, viewer, inactive user, and cross-workspace outsider."""
    app_engine, _ = auth_engines
    factory: sessionmaker[Session] = create_session_factory(app_engine)
    password = "TestPassword!123"
    hashed = hash_password(password)

    with factory() as session:
        admin = User(email="admin@test.local", hashed_password=hashed, full_name="Admin")
        dev = User(email="dev@test.local", hashed_password=hashed, full_name="Developer")
        viewer = User(email="viewer@test.local", hashed_password=hashed, full_name="Viewer")
        outsider = User(email="outsider@test.local", hashed_password=hashed, full_name="Outsider")
        inactive = User(
            email="inactive@test.local",
            hashed_password=hashed,
            full_name="Inactive",
            is_active=False,
        )
        session.add_all([admin, dev, viewer, outsider, inactive])
        session.flush()

        ws_primary = Workspace(name="Primary WS", slug="primary-ws", owner_id=admin.id)
        ws_other = Workspace(name="Other WS", slug="other-ws", owner_id=outsider.id)
        session.add_all([ws_primary, ws_other])
        session.flush()

        session.add_all(
            [
                WorkspaceMember(workspace_id=ws_primary.id, user_id=admin.id, role="admin"),
                WorkspaceMember(workspace_id=ws_primary.id, user_id=dev.id, role="developer"),
                WorkspaceMember(workspace_id=ws_primary.id, user_id=viewer.id, role="viewer"),
                WorkspaceMember(workspace_id=ws_other.id, user_id=outsider.id, role="developer"),
                # Dev also belongs to ws_other to test multi-workspace header requirement
                WorkspaceMember(workspace_id=ws_other.id, user_id=dev.id, role="viewer"),
            ]
        )
        session.commit()
        return {
            "password": password,
            "primary_ws_id": str(ws_primary.id),
            "other_ws_id": str(ws_other.id),
        }


@pytest.fixture()
def auth_client(auth_engines: tuple[Engine, Engine]) -> Generator[TestClient, None, None]:
    """FastAPI TestClient wired to isolated iap_test_db."""
    app_engine, _ = auth_engines
    factory: sessionmaker[Session] = create_session_factory(app_engine)
    test_settings = Settings(_env_file=None, app_env="test")
    app = create_app(test_settings)

    def _override_db() -> Generator[Session, None, None]:
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_settings] = lambda: test_settings
    app.dependency_overrides[get_db] = _override_db

    with TestClient(app) as client:
        yield client


def _login(client: TestClient, email: str, password: str) -> str:
    resp = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    data = resp.json()
    assert "hashed_password" not in data["user"]
    return str(data["access_token"])


def test_login_and_me_and_workspaces_flow(
    auth_client: TestClient,
    rbac_world: dict[str, object],
) -> None:
    """Login validates credentials, never exposes password hashes, and /me lists workspaces."""
    password = str(rbac_world["password"])

    # Wrong password -> 401
    assert (
        auth_client.post(
            "/api/v1/auth/login",
            json={"email": "dev@test.local", "password": "wrong"},
        ).status_code
        == 401
    )

    # Unknown email -> 401
    assert (
        auth_client.post(
            "/api/v1/auth/login",
            json={"email": "nobody@test.local", "password": password},
        ).status_code
        == 401
    )

    # Inactive user -> 401
    assert (
        auth_client.post(
            "/api/v1/auth/login",
            json={"email": "inactive@test.local", "password": password},
        ).status_code
        == 401
    )

    # Unauthenticated /me and /workspaces -> 401
    assert auth_client.get("/api/v1/auth/me").status_code == 401
    assert auth_client.get("/api/v1/workspaces").status_code == 401

    token = _login(auth_client, "dev@test.local", password)
    me_resp = auth_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert me_resp.status_code == 200
    me_data = me_resp.json()
    assert me_data["user"]["email"] == "dev@test.local"
    assert "hashed_password" not in me_data["user"]
    assert len(me_data["workspaces"]) == 2

    ws_resp = auth_client.get(
        "/api/v1/workspaces",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert ws_resp.status_code == 200
    assert len(ws_resp.json()) == 2


def test_workspace_rbac_matrix(
    auth_client: TestClient,
    rbac_world: dict[str, object],
) -> None:
    """Enforce admin/developer/viewer and cross-workspace isolation across CRUD endpoints."""
    password = str(rbac_world["password"])
    primary_ws = str(rbac_world["primary_ws_id"])
    other_ws = str(rbac_world["other_ws_id"])

    admin_token = _login(auth_client, "admin@test.local", password)
    dev_token = _login(auth_client, "dev@test.local", password)
    viewer_token = _login(auth_client, "viewer@test.local", password)
    outsider_token = _login(auth_client, "outsider@test.local", password)

    # Multi-workspace user omitting X-Workspace-Id -> 422
    assert (
        auth_client.get(
            "/api/v1/integrations",
            headers={"Authorization": f"Bearer {dev_token}"},
        ).status_code
        == 422
    )

    # Admin creates case cleanly
    admin_create = auth_client.post(
        "/api/v1/integrations",
        headers={"Authorization": f"Bearer {admin_token}", "X-Workspace-Id": primary_ws},
        json={"title": "Admin Case", "goal": "Admin creates integration case"},
    )
    assert admin_create.status_code == 201
    case_id = admin_create.json()["id"]

    # Developer creates and updates case in primary_ws
    dev_create = auth_client.post(
        "/api/v1/integrations",
        headers={"Authorization": f"Bearer {dev_token}", "X-Workspace-Id": primary_ws},
        json={"title": "Dev Case", "goal": "Developer creates integration case"},
    )
    assert dev_create.status_code == 201

    assert (
        auth_client.patch(
            f"/api/v1/integrations/{case_id}",
            headers={"Authorization": f"Bearer {dev_token}", "X-Workspace-Id": primary_ws},
            json={"title": "Updated By Dev"},
        ).status_code
        == 200
    )

    # Developer only holds 'viewer' role in other_ws -> cannot create in other_ws (403)
    assert (
        auth_client.post(
            "/api/v1/integrations",
            headers={"Authorization": f"Bearer {dev_token}", "X-Workspace-Id": other_ws},
            json={"title": "Blocked In Other", "goal": "Viewer role in other workspace"},
        ).status_code
        == 403
    )

    # Viewer can read, but POST and PATCH are forbidden (403)
    assert (
        auth_client.get(
            "/api/v1/integrations",
            headers={"Authorization": f"Bearer {viewer_token}"},
        ).status_code
        == 200
    )
    assert (
        auth_client.get(
            f"/api/v1/integrations/{case_id}",
            headers={"Authorization": f"Bearer {viewer_token}"},
        ).status_code
        == 200
    )
    assert (
        auth_client.post(
            "/api/v1/integrations",
            headers={"Authorization": f"Bearer {viewer_token}"},
            json={"title": "Blocked", "goal": "Viewer cannot create"},
        ).status_code
        == 403
    )
    assert (
        auth_client.patch(
            f"/api/v1/integrations/{case_id}",
            headers={"Authorization": f"Bearer {viewer_token}"},
            json={"title": "Blocked"},
        ).status_code
        == 403
    )

    # Outsider cannot access primary_ws at all (403)
    for method, url in (
        ("GET", "/api/v1/integrations"),
        ("GET", f"/api/v1/integrations/{case_id}"),
        ("POST", "/api/v1/integrations"),
        ("PATCH", f"/api/v1/integrations/{case_id}"),
    ):
        resp = auth_client.request(
            method,
            url,
            headers={"Authorization": f"Bearer {outsider_token}", "X-Workspace-Id": primary_ws},
            json={"title": "X", "goal": "Unauthorized workspace"}
            if method in {"POST", "PATCH"}
            else None,
        )
        assert resp.status_code == 403


def test_seed_dev_data_idempotent_in_development_mode(
    auth_engines: tuple[Engine, Engine],
) -> None:
    """Dev seed creates workspace and 3 RBAC users idempotently when APP_ENV=development."""
    app_engine, _ = auth_engines
    factory: sessionmaker[Session] = create_session_factory(app_engine)
    dev_settings = Settings(_env_file=None, app_env="development")

    with factory() as session:
        seed_dev_data(session, dev_settings, password="SeedPass!123")
        seed_dev_data(session, dev_settings, password="SeedPass!123")

        ws = session.query(Workspace).filter_by(slug="dev-workspace").one()
        members = session.query(WorkspaceMember).filter_by(workspace_id=ws.id).all()
        assert {m.role for m in members} == {"admin", "developer", "viewer"}
        assert uuid.UUID(str(ws.owner_id))
