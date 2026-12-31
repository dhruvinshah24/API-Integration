"""HTTPX TestClient integration tests for health and Integration Case CRUD APIs."""

from __future__ import annotations

import os
import uuid
from collections.abc import Generator
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.core.config import Settings, get_settings
from app.core.security import create_access_token, hash_password
from app.db.models import User, Workspace, WorkspaceMember
from app.db.session import create_db_engine, create_session_factory, get_db
from app.main import create_app

pytestmark = pytest.mark.integration

_BACKEND_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def migrated_test_db_url() -> Generator[str, None, None]:
    """Ensure isolated iap_test_db is migrated to head for API tests."""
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
def api_db_engines(
    migrated_test_db_url: str,
) -> Generator[tuple[Engine, Engine], None, None]:
    """Provide runtime app engine and migrator cleanup engine on iap_test_db."""
    app_engine = create_db_engine(migrated_test_db_url)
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
def test_settings() -> Settings:
    """Shared Settings for JWT issuance and TestClient verification."""
    return Settings(_env_file=None, app_env="test")


@pytest.fixture()
def seeded_actors(
    api_db_engines: tuple[Engine, Engine],
    test_settings: Settings,
) -> dict[str, object]:
    """Seed users, workspaces, memberships, and JWTs in isolated iap_test_db."""
    app_engine, _ = api_db_engines
    factory: sessionmaker[Session] = create_session_factory(app_engine)
    pw = hash_password("TestPass!123")
    with factory() as session:
        dev_user = User(email="dev@test.local", hashed_password=pw, full_name="Dev")
        viewer_user = User(email="viewer@test.local", hashed_password=pw, full_name="Viewer")
        outsider_user = User(email="out@test.local", hashed_password=pw, full_name="Outsider")
        session.add_all([dev_user, viewer_user, outsider_user])
        session.flush()

        ws_primary = Workspace(name="Primary WS", slug="primary-ws", owner_id=dev_user.id)
        ws_other = Workspace(name="Other WS", slug="other-ws", owner_id=outsider_user.id)
        session.add_all([ws_primary, ws_other])
        session.flush()

        session.add_all(
            [
                WorkspaceMember(workspace_id=ws_primary.id, user_id=dev_user.id, role="developer"),
                WorkspaceMember(workspace_id=ws_primary.id, user_id=viewer_user.id, role="viewer"),
                WorkspaceMember(
                    workspace_id=ws_other.id, user_id=outsider_user.id, role="developer"
                ),
            ]
        )
        session.commit()

        dev_token, _ = create_access_token(
            user_id=dev_user.id, email=dev_user.email, settings=test_settings
        )
        viewer_token, _ = create_access_token(
            user_id=viewer_user.id, email=viewer_user.email, settings=test_settings
        )
        outsider_token, _ = create_access_token(
            user_id=outsider_user.id, email=outsider_user.email, settings=test_settings
        )
        return {
            "dev_token": dev_token,
            "viewer_token": viewer_token,
            "outsider_token": outsider_token,
            "primary_ws_id": ws_primary.id,
            "other_ws_id": ws_other.id,
        }


@pytest.fixture()
def client(
    api_db_engines: tuple[Engine, Engine],
    test_settings: Settings,
) -> Generator[TestClient, None, None]:
    """FastAPI TestClient wired to isolated iap_test_db."""
    app_engine, _ = api_db_engines
    factory: sessionmaker[Session] = create_session_factory(app_engine)
    app = create_app(test_settings)

    def _override_db() -> Generator[Session, None, None]:
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_settings] = lambda: test_settings
    app.dependency_overrides[get_db] = _override_db

    with TestClient(app) as test_client:
        yield test_client


def _auth_headers(token: object, workspace_id: object) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "X-Workspace-Id": str(workspace_id),
    }


def test_health_ok_and_degraded(client: TestClient) -> None:
    """Health check reports 200 when DB is reachable and 503 when DB fails."""
    resp = client.get("/api/v1/health", headers={"X-Request-ID": "health-req-1"})
    assert resp.status_code == 200
    assert resp.headers["X-Request-ID"] == "health-req-1"
    assert resp.json()["status"] == "ok"
    assert resp.json()["database"] == "ok"

    class _BrokenSession:
        def execute(self, _stmt: object) -> None:
            raise SQLAlchemyError("db offline")

    app = client.app
    original_get_db = app.dependency_overrides[get_db]  # type: ignore[attr-defined]
    app.dependency_overrides[get_db] = lambda: _BrokenSession()  # type: ignore[attr-defined]
    try:
        degraded = client.get("/api/v1/health")
        assert degraded.status_code == 503
        assert degraded.json()["status"] == "degraded"
        assert degraded.json()["database"] == "unavailable"
    finally:
        app.dependency_overrides[get_db] = original_get_db  # type: ignore[attr-defined]


def test_unauthenticated_and_unauthorized_calls_blocked(
    client: TestClient,
    seeded_actors: dict[str, object],
) -> None:
    """Unauthenticated, cross-workspace, and viewer write requests are rejected."""
    assert client.get("/api/v1/integrations").status_code == 401

    assert (
        client.get(
            "/api/v1/integrations",
            headers=_auth_headers(seeded_actors["outsider_token"], seeded_actors["primary_ws_id"]),
        ).status_code
        == 403
    )

    assert (
        client.post(
            "/api/v1/integrations",
            headers=_auth_headers(seeded_actors["viewer_token"], seeded_actors["primary_ws_id"]),
            json={"title": "Blocked", "goal": "Viewer cannot write"},
        ).status_code
        == 403
    )


def test_integration_case_crud_lifecycle(
    client: TestClient,
    seeded_actors: dict[str, object],
) -> None:
    """Test create, invalid payload, list/pagination, get, 404, patch, and restricted fields."""
    dev_headers = _auth_headers(seeded_actors["dev_token"], seeded_actors["primary_ws_id"])
    outsider_headers = _auth_headers(
        seeded_actors["outsider_token"], seeded_actors["other_ws_id"]
    )

    # Invalid payload -> 422
    bad_resp = client.post(
        "/api/v1/integrations",
        headers=dev_headers,
        json={"title": "ab", "goal": "no", "repo_source_path": "../escape"},
    )
    assert bad_resp.status_code == 422

    # Create 3 cases
    created_ids: list[str] = []
    for idx in range(1, 4):
        create_resp = client.post(
            "/api/v1/integrations",
            headers=dev_headers,
            json={
                "title": f"OCR Provider {idx}",
                "goal": f"Integrate OCR endpoint #{idx}",
                "constraints_json": {"timeout_s": 10 + idx},
                "repo_source_path": "samples/target-fastapi-app",
            },
        )
        assert create_resp.status_code == 201
        body = create_resp.json()
        assert body["status"] == "intake"
        assert body["current_stage"] == 1
        assert body["workspace_id"] == str(seeded_actors["primary_ws_id"])
        created_ids.append(body["id"])

    # Pagination & status filter
    page_resp = client.get(
        "/api/v1/integrations?status=intake&limit=2&offset=1",
        headers=dev_headers,
    )
    assert page_resp.status_code == 200
    page = page_resp.json()
    assert page["total"] == 3
    assert len(page["items"]) == 2
    assert page["limit"] == 2
    assert page["offset"] == 1

    # Retrieve existing case
    target_id = created_ids[0]
    get_resp = client.get(f"/api/v1/integrations/{target_id}", headers=dev_headers)
    assert get_resp.status_code == 200
    assert get_resp.json()["title"] == "OCR Provider 1"

    # Cross-workspace isolation returns 404
    cross_ws_resp = client.get(f"/api/v1/integrations/{target_id}", headers=outsider_headers)
    assert cross_ws_resp.status_code == 404

    # Nonexistent ID returns 404
    missing_id = uuid.uuid4()
    assert client.get(f"/api/v1/integrations/{missing_id}", headers=dev_headers).status_code == 404
    assert (
        client.patch(
            f"/api/v1/integrations/{missing_id}",
            headers=dev_headers,
            json={"title": "Updated"},
        ).status_code
        == 404
    )

    # Update permitted fields
    patch_resp = client.patch(
        f"/api/v1/integrations/{target_id}",
        headers=dev_headers,
        json={"title": "OCR Provider 1 Updated", "constraints_json": {"timeout_s": 30}},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["title"] == "OCR Provider 1 Updated"
    assert patch_resp.json()["constraints_json"] == {"timeout_s": 30}

    # Prevent updates to restricted fields
    restricted_resp = client.patch(
        f"/api/v1/integrations/{target_id}",
        headers=dev_headers,
        json={"status": "approved", "current_stage": 9},
    )
    assert restricted_resp.status_code == 422

    # Confirm DB remained unchanged after restricted PATCH
    verify_resp = client.get(f"/api/v1/integrations/{target_id}", headers=dev_headers)
    assert verify_resp.json()["status"] == "intake"
    assert verify_resp.json()["current_stage"] == 1
