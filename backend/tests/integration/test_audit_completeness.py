"""End-to-end integration tests for Phase 1 audit completeness and immutability."""

from __future__ import annotations

import os
from collections.abc import Generator
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.core.config import Settings, get_settings
from app.core.security import hash_password
from app.db.models import AuditEvent, User, Workspace, WorkspaceMember
from app.db.session import create_db_engine, create_session_factory, get_db
from app.main import create_app
from app.worker.runner import ExecutionWorker

pytestmark = pytest.mark.integration

_BACKEND_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def migrated_audit_db_url() -> Generator[str, None, None]:
    """Ensure isolated iap_test_db is migrated for audit completeness tests."""
    settings = get_settings()
    migration_url = settings.test_migration_database_url
    assert "iap_test_db" in migration_url
    cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    os.environ["ALEMBIC_DATABASE_URL"] = migration_url
    command.upgrade(cfg, "head")
    with create_db_engine(get_settings().test_migration_database_url).begin() as conn:
        conn.execute(
            text(
                "TRUNCATE TABLE audit_events, idempotency_keys, jobs, "
                "integration_cases, workspace_members, workspaces, users CASCADE"
            )
        )

    try:
        yield settings.test_database_url
    finally:
        os.environ.pop("ALEMBIC_DATABASE_URL", None)


@pytest.fixture()
def audit_app(
    migrated_audit_db_url: str,
) -> Generator[tuple[TestClient, sessionmaker[Session], Engine], None, None]:
    """Build TestClient, session_factory (`iap_app`), and test engine on iap_test_db."""
    engine = create_db_engine(migrated_audit_db_url, pool_size=6, max_overflow=4)
    session_factory = create_session_factory(engine)
    test_settings = Settings(
        database_url=migrated_audit_db_url,
        jwt_secret_key="audit-completeness-test-secret-key-32-chars",
        worker_poll_interval_seconds=0.1,
    )
    app = create_app(test_settings)

    def _override_get_db() -> Generator[Session, None, None]:
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    def _override_settings() -> Settings:
        return test_settings

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_settings] = _override_settings

    with create_db_engine(get_settings().test_migration_database_url).begin() as conn:
        conn.execute(
            text(
                "TRUNCATE TABLE audit_events, idempotency_keys, jobs, "
                "integration_cases, workspace_members, workspaces, users CASCADE"
            )
        )

    try:
        with TestClient(app) as client:
            yield client, session_factory, engine
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
        with create_db_engine(get_settings().test_migration_database_url).begin() as conn:
            conn.execute(
                text(
                    "TRUNCATE TABLE audit_events, idempotency_keys, jobs, "
                    "integration_cases, workspace_members, workspaces, users CASCADE"
                )
            )


def test_phase1_mutations_emit_complete_traceable_audit_events(
    audit_app: tuple[TestClient, sessionmaker[Session], Engine],
) -> None:
    """Every Phase 1 auth, case, workflow, idempotency, job, and worker event persists."""
    client, session_factory, engine = audit_app

    with session_factory() as db:
        dev_user = User(
            email="auditor@example.com",
            full_name="Audit Engineer",
            hashed_password=hash_password("CorrectPassword123!"),
            is_active=True,
        )
        inactive_user = User(
            email="inactive@example.com",
            full_name="Inactive User",
            hashed_password=hash_password("InactivePass123!"),
            is_active=False,
        )
        viewer_user = User(
            email="audit-viewer@example.com",
            full_name="Viewer User",
            hashed_password=hash_password("ViewerPass123!"),
            is_active=True,
        )
        db.add_all([dev_user, inactive_user, viewer_user])
        db.flush()
        ws = Workspace(name="Audit WS", slug="audit-ws", owner_id=dev_user.id)
        other_ws = Workspace(name="Other WS", slug="other-ws", owner_id=dev_user.id)
        db.add_all([ws, other_ws])
        db.flush()
        db.add_all(
            [
                WorkspaceMember(workspace_id=ws.id, user_id=dev_user.id, role="developer"),
                WorkspaceMember(workspace_id=ws.id, user_id=viewer_user.id, role="viewer"),
            ]
        )
        db.commit()
        user_id = dev_user.id
        ws_id = str(ws.id)
        other_ws_id = str(other_ws.id)

    # 1. Failed logins -> auth.login.failed with correlation ID and zero password leakage
    bad_resp = client.post(
        "/api/v1/auth/login",
        json={"email": "auditor@example.com", "password": "WrongPassword!"},
        headers={"X-Request-ID": "cid-login-fail-1"},
    )
    assert bad_resp.status_code == 401

    unknown_resp = client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@example.com", "password": "SomePassword!"},
        headers={"X-Request-ID": "cid-login-fail-2"},
    )
    assert unknown_resp.status_code == 401

    inactive_resp = client.post(
        "/api/v1/auth/login",
        json={"email": "inactive@example.com", "password": "InactivePass123!"},
        headers={"X-Request-ID": "cid-login-inactive"},
    )
    assert inactive_resp.status_code == 401

    # Authorization failures -> auth.access.denied
    viewer_login = client.post(
        "/api/v1/auth/login",
        json={"email": "audit-viewer@example.com", "password": "ViewerPass123!"},
        headers={"X-Request-ID": "cid-viewer-login"},
    )
    assert viewer_login.status_code == 200
    viewer_token = viewer_login.json()["access_token"]

    denied_role = client.post(
        "/api/v1/integrations",
        json={"title": "Denied", "goal": "Viewer cannot write"},
        headers={
            "Authorization": f"Bearer {viewer_token}",
            "X-Workspace-Id": ws_id,
            "X-Request-ID": "cid-denied-role",
        },
    )
    assert denied_role.status_code == 403

    denied_ws = client.get(
        "/api/v1/integrations",
        headers={
            "Authorization": f"Bearer {viewer_token}",
            "X-Workspace-Id": other_ws_id,
            "X-Request-ID": "cid-denied-ws",
        },
    )
    assert denied_ws.status_code == 403

    # 2. Successful login -> auth.login.succeeded
    ok_resp = client.post(
        "/api/v1/auth/login",
        json={"email": "auditor@example.com", "password": "CorrectPassword123!"},
        headers={"X-Request-ID": "cid-login-ok"},
    )
    assert ok_resp.status_code == 200
    token = ok_resp.json()["access_token"]
    auth_headers = {"Authorization": f"Bearer {token}", "X-Workspace-Id": ws_id}

    # 3. Create & update case -> case.created, case.updated
    create_resp = client.post(
        "/api/v1/integrations",
        json={"title": "Audit Case", "goal": "Verify end-to-end Phase 1 audit coverage"},
        headers={**auth_headers, "X-Request-ID": "cid-case-create"},
    )
    assert create_resp.status_code == 201
    case_id = create_resp.json()["id"]

    patch_resp = client.patch(
        f"/api/v1/integrations/{case_id}",
        json={"title": "Audit Case Updated"},
        headers={**auth_headers, "X-Request-ID": "cid-case-update"},
    )
    assert patch_resp.status_code == 200

    # 4. Workflow transition -> case.state_transitioned
    wf_resp = client.post(
        f"/api/v1/integrations/{case_id}/workflow/transitions",
        json={"target_state": "docs_ingested", "reason": "Uploaded sample OpenAPI"},
        headers={**auth_headers, "X-Request-ID": "cid-wf-transition"},
    )
    assert wf_resp.status_code == 200

    # 5. Job create + idempotency conflict + cancel
    # -> emits job.created, idempotency.conflict, job.cancelled
    job_create = client.post(
        f"/api/v1/integrations/{case_id}/jobs",
        json={"job_type": "dummy_noop", "payload_json": {"steps": 1}},
        headers={**auth_headers, "Idempotency-Key": "idem-audit-1", "X-Request-ID": "cid-job-1"},
    )
    assert job_create.status_code == 202
    job1_id = job_create.json()["id"]

    conflict_resp = client.post(
        f"/api/v1/integrations/{case_id}/jobs",
        json={"job_type": "dummy_noop", "payload_json": {"steps": 5}},
        headers={**auth_headers, "Idempotency-Key": "idem-audit-1", "X-Request-ID": "cid-idem-err"},
    )
    assert conflict_resp.status_code == 409

    cancel_resp = client.post(
        f"/api/v1/jobs/{job1_id}/cancel",
        headers={**auth_headers, "X-Request-ID": "cid-job-cancel"},
    )
    assert cancel_resp.status_code == 200

    # 6. Second job executed by ExecutionWorker -> job.claimed, job.heartbeat, job.succeeded
    job2_create = client.post(
        f"/api/v1/integrations/{case_id}/jobs",
        json={"job_type": "dummy_noop", "payload_json": {"steps": 1}},
        headers={**auth_headers, "Idempotency-Key": "idem-audit-2", "X-Request-ID": "cid-job-2"},
    )
    assert job2_create.status_code == 202

    worker = ExecutionWorker(
        settings=Settings(
            database_url=get_settings().test_database_url,
            jwt_secret_key="audit-completeness-test-secret-key-32-chars",
        ),
        session_factory=session_factory,
        worker_id="audit-test-worker",
    )
    summary = worker.run_once()
    assert summary["succeeded"] == 1

    # Verify DB audit events & correlation IDs & no secret leakage
    with session_factory() as db:
        all_events = list(db.execute(select(AuditEvent).order_by(AuditEvent.created_at)).scalars())

    by_type = {ev.event_type: ev for ev in all_events}
    expected_types = {
        "auth.login.failed",
        "auth.login.succeeded",
        "auth.access.denied",
        "case.created",
        "case.updated",
        "case.state_transitioned",
        "job.created",
        "idempotency.conflict",
        "job.cancelled",
        "job.claimed",
        "job.heartbeat",
        "job.succeeded",
    }
    assert expected_types.issubset(by_type.keys())

    # HTTP-triggered events retain correlation_ids & timestamps & no secret strings
    http_events = [
        ev for ev in all_events if ev.correlation_id and ev.correlation_id.startswith("cid-")
    ]
    assert {ev.correlation_id for ev in http_events} >= {
        "cid-login-fail-1",
        "cid-login-fail-2",
        "cid-login-inactive",
        "cid-viewer-login",
        "cid-denied-role",
        "cid-denied-ws",
        "cid-login-ok",
        "cid-case-create",
        "cid-case-update",
        "cid-wf-transition",
        "cid-job-1",
        "cid-idem-err",
        "cid-job-cancel",
        "cid-job-2",
    }
    assert by_type["auth.login.succeeded"].actor_id == user_id
    for ev in all_events:
        assert ev.created_at is not None
        serialized_details = str(ev.details_json)
        assert "WrongPassword!" not in serialized_details
        assert "CorrectPassword123!" not in serialized_details
        assert "InactivePass123!" not in serialized_details
        assert "ViewerPass123!" not in serialized_details

    # Case-scoped audit endpoint returns all case-bound events
    audit_api = client.get(f"/api/v1/integrations/{case_id}/audit?limit=100", headers=auth_headers)
    assert audit_api.status_code == 200
    api_types = {item["event_type"] for item in audit_api.json()["items"]}
    assert {
        "case.created",
        "case.updated",
        "case.state_transitioned",
        "job.created",
        "idempotency.conflict",
        "job.cancelled",
        "job.claimed",
        "job.heartbeat",
        "job.succeeded",
    }.issubset(api_types)

    # Confirm runtime role (iap_app) cannot UPDATE or DELETE audit_events
    with pytest.raises(ProgrammingError), engine.begin() as conn:
        conn.execute(text("UPDATE audit_events SET event_type = 'tampered'"))
    with pytest.raises(ProgrammingError), engine.begin() as conn:
        conn.execute(text("DELETE FROM audit_events"))
