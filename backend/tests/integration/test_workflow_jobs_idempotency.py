"""Integration tests for workflow transitions, jobs, idempotency, concurrency, and audit."""

from __future__ import annotations

import os
import uuid
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.core.config import Settings, get_settings
from app.core.errors import ConflictError
from app.core.security import create_access_token, hash_password
from app.db.models import AuditEvent, IntegrationCase, Job, User, Workspace, WorkspaceMember
from app.db.session import create_db_engine, create_session_factory, get_db
from app.main import create_app
from app.schemas.job import JobCreateRequest, JobStatus, JobType
from app.services.jobs.service import JobService
from app.services.workflow.service import WorkflowService
from app.services.workflow.state_machine import WorkflowState

pytestmark = pytest.mark.integration

_BACKEND_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def migrated_m15_db_url() -> Generator[str, None, None]:
    """Ensure isolated iap_test_db is migrated to latest revision."""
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
def m15_engines(migrated_m15_db_url: str) -> Generator[tuple[Engine, Engine], None, None]:
    """Provide runtime app engine (iap_app) and cleanup engine on iap_test_db."""
    app_engine = create_db_engine(migrated_m15_db_url, pool_size=10, max_overflow=10)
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
    return Settings(_env_file=None, app_env="test")


@pytest.fixture()
def seeded_world(
    m15_engines: tuple[Engine, Engine],
    test_settings: Settings,
) -> dict[str, object]:
    """Seed developer, viewer, outsider, workspaces, and an initial IntegrationCase."""
    app_engine, _ = m15_engines
    factory: sessionmaker[Session] = create_session_factory(app_engine)
    pw = hash_password("TestPass!123")
    with factory() as session:
        dev = User(email="dev@m15.local", hashed_password=pw, full_name="Developer")
        viewer = User(email="viewer@m15.local", hashed_password=pw, full_name="Viewer")
        outsider = User(email="outsider@m15.local", hashed_password=pw, full_name="Outsider")
        session.add_all([dev, viewer, outsider])
        session.flush()

        ws_primary = Workspace(name="Primary WS", slug="m15-primary", owner_id=dev.id)
        ws_other = Workspace(name="Other WS", slug="m15-other", owner_id=outsider.id)
        session.add_all([ws_primary, ws_other])
        session.flush()

        session.add_all(
            [
                WorkspaceMember(workspace_id=ws_primary.id, user_id=dev.id, role="developer"),
                WorkspaceMember(workspace_id=ws_primary.id, user_id=viewer.id, role="viewer"),
                WorkspaceMember(workspace_id=ws_other.id, user_id=outsider.id, role="developer"),
            ]
        )
        case = IntegrationCase(
            workspace_id=ws_primary.id,
            created_by=dev.id,
            title="Webhook Messaging Case",
            goal="Integrate messaging API",
        )
        session.add(case)
        session.commit()

        dev_token, _ = create_access_token(
            user_id=dev.id, email=dev.email, settings=test_settings
        )
        viewer_token, _ = create_access_token(
            user_id=viewer.id, email=viewer.email, settings=test_settings
        )
        outsider_token, _ = create_access_token(
            user_id=outsider.id, email=outsider.email, settings=test_settings
        )
        return {
            "dev_id": dev.id,
            "ws_id": ws_primary.id,
            "other_ws_id": ws_other.id,
            "case_id": case.id,
            "dev_token": dev_token,
            "viewer_token": viewer_token,
            "outsider_token": outsider_token,
        }


@pytest.fixture()
def client(
    m15_engines: tuple[Engine, Engine],
    test_settings: Settings,
) -> Generator[TestClient, None, None]:
    app_engine, _ = m15_engines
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

    with TestClient(app) as c:
        yield c


def _headers(token: object, ws_id: object, *, idem: str | None = None) -> dict[str, str]:
    hdrs = {
        "Authorization": f"Bearer {token}",
        "X-Workspace-Id": str(ws_id),
    }
    if idem is not None:
        hdrs["Idempotency-Key"] = idem
    return hdrs


def test_workflow_transitions_rbac_and_audit_history(
    client: TestClient,
    seeded_world: dict[str, object],
) -> None:
    """Verify state inspection, legal/illegal transitions, stale guards, RBAC, and audit."""
    ws_id = seeded_world["ws_id"]
    case_id = seeded_world["case_id"]
    dev_hdrs = _headers(seeded_world["dev_token"], ws_id)
    viewer_hdrs = _headers(seeded_world["viewer_token"], ws_id)
    outsider_hdrs = _headers(seeded_world["outsider_token"], seeded_world["other_ws_id"])

    # Viewer can inspect workflow
    inspect_resp = client.get(f"/api/v1/integrations/{case_id}/workflow", headers=viewer_hdrs)
    assert inspect_resp.status_code == 200
    assert inspect_resp.json()["status"] == "intake"
    assert inspect_resp.json()["current_stage"] == 1

    # Viewer cannot trigger transitions (403)
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/workflow/transitions",
            headers=viewer_hdrs,
            json={"target_state": "docs_ingested"},
        ).status_code
        == 403
    )

    # Cross-workspace outsider cannot inspect or transition (404)
    assert (
        client.get(f"/api/v1/integrations/{case_id}/workflow", headers=outsider_hdrs).status_code
        == 404
    )

    # Illegal direct status modification via PATCH rejected (422)
    assert (
        client.patch(
            f"/api/v1/integrations/{case_id}",
            headers=dev_hdrs,
            json={"status": "approved"},
        ).status_code
        == 422
    )

    # Illegal workflow jump rejected (409)
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/workflow/transitions",
            headers=dev_hdrs,
            json={"target_state": "approved"},
        ).status_code
        == 409
    )

    # Valid transition intake -> docs_ingested
    t1 = client.post(
        f"/api/v1/integrations/{case_id}/workflow/transitions",
        headers={**dev_hdrs, "X-Request-ID": "wf-corr-1"},
        json={"target_state": "docs_ingested", "expected_state": "intake", "reason": "Docs added"},
    )
    assert t1.status_code == 200
    assert t1.json()["status"] == "docs_ingested"
    assert t1.json()["current_stage"] == 2

    # Stale expected_state rejected (409)
    stale = client.post(
        f"/api/v1/integrations/{case_id}/workflow/transitions",
        headers=dev_hdrs,
        json={"target_state": "spec_ready", "expected_state": "intake"},
    )
    assert stale.status_code == 409

    # Audit event persisted with correlation ID
    audit_resp = client.get(f"/api/v1/integrations/{case_id}/audit", headers=viewer_hdrs)
    assert audit_resp.status_code == 200
    events = audit_resp.json()["items"]
    assert len(events) == 1
    assert events[0]["event_type"] == "case.state_transitioned"
    assert events[0]["correlation_id"] == "wf-corr-1"
    assert events[0]["details_json"]["from_status"] == "intake"
    assert events[0]["details_json"]["to_status"] == "docs_ingested"


def test_job_lifecycle_idempotency_cancel_retry_and_permissions(
    client: TestClient,
    m15_engines: tuple[Engine, Engine],
    seeded_world: dict[str, object],
) -> None:
    """Verify job creation, idempotency replay/conflict, cancel, retry limit, and audit."""
    ws_id = uuid.UUID(str(seeded_world["ws_id"]))
    case_id = uuid.UUID(str(seeded_world["case_id"]))
    dev_hdrs = _headers(seeded_world["dev_token"], ws_id)
    viewer_hdrs = _headers(seeded_world["viewer_token"], ws_id)
    outsider_hdrs = _headers(seeded_world["outsider_token"], seeded_world["other_ws_id"])

    # Missing Idempotency-Key -> 422
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/jobs",
            headers=dev_hdrs,
            json={"job_type": "dummy_noop"},
        ).status_code
        == 422
    )

    # Viewer cannot create job (403)
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/jobs",
            headers=_headers(seeded_world["viewer_token"], ws_id, idem="viewer-key"),
            json={"job_type": "dummy_noop"},
        ).status_code
        == 403
    )

    # Create job with Idempotency-Key
    create1 = client.post(
        f"/api/v1/integrations/{case_id}/jobs",
        headers=_headers(seeded_world["dev_token"], ws_id, idem="job-key-001"),
        json={"job_type": "dummy_noop", "payload_json": {"note": "alpha"}, "max_attempts": 2},
    )
    assert create1.status_code == 202
    assert create1.headers["X-Idempotency-Replayed"] == "false"
    job_id = uuid.UUID(create1.json()["id"])
    assert create1.json()["status"] == "queued"

    # Exact duplicate returns same job_id without creating a second job
    create2 = client.post(
        f"/api/v1/integrations/{case_id}/jobs",
        headers=_headers(seeded_world["dev_token"], ws_id, idem="job-key-001"),
        json={"job_type": "dummy_noop", "payload_json": {"note": "alpha"}, "max_attempts": 2},
    )
    assert create2.status_code == 202
    assert create2.headers["X-Idempotency-Replayed"] == "true"
    assert create2.json()["id"] == str(job_id)

    # Same key with different payload -> 409 Conflict + idempotency.conflict audit event
    conflict = client.post(
        f"/api/v1/integrations/{case_id}/jobs",
        headers=_headers(seeded_world["dev_token"], ws_id, idem="job-key-001"),
        json={"job_type": "dummy_noop", "payload_json": {"note": "beta"}, "max_attempts": 2},
    )
    assert conflict.status_code == 409

    # Viewer can read & list jobs; outsider gets 404
    assert client.get(f"/api/v1/jobs/{job_id}", headers=viewer_hdrs).status_code == 200
    assert client.get(f"/api/v1/jobs/{job_id}", headers=outsider_hdrs).status_code == 404
    list_resp = client.get(f"/api/v1/jobs?case_id={case_id}", headers=viewer_hdrs)
    assert list_resp.status_code == 200
    assert list_resp.json()["total"] == 1

    # Viewer cannot cancel or retry (403)
    assert client.post(f"/api/v1/jobs/{job_id}/cancel", headers=viewer_hdrs).status_code == 403
    assert client.post(f"/api/v1/jobs/{job_id}/retry", headers=viewer_hdrs).status_code == 403

    # Transition job queued -> running -> failed (attempt 1/2), verifying running cancel blocked
    app_engine, _ = m15_engines
    factory = sessionmaker(bind=app_engine, class_=Session, expire_on_commit=False)
    with factory() as session:
        svc = JobService(session)
        svc.transition_job_status(
            job_id=job_id,
            workspace_id=ws_id,
            target_status=JobStatus.RUNNING,
            actor_type="worker",
            lease_owner="worker-1",
            increment_attempt=True,
            progress_pct=25,
        )

    assert client.post(f"/api/v1/jobs/{job_id}/cancel", headers=dev_hdrs).status_code == 409

    with factory() as session:
        svc = JobService(session)
        svc.transition_job_status(
            job_id=job_id,
            workspace_id=ws_id,
            target_status=JobStatus.FAILED,
            actor_type="worker",
            error_json={"message": "transient error"},
        )

    # Retry succeeds (attempt 1 < max_attempts 2)
    retry1 = client.post(f"/api/v1/jobs/{job_id}/retry", headers=dev_hdrs)
    assert retry1.status_code == 200
    assert retry1.json()["status"] == "queued"

    # Exhaust second attempt -> retry now blocked with 409
    with factory() as session:
        svc = JobService(session)
        svc.transition_job_status(
            job_id=job_id,
            workspace_id=ws_id,
            target_status=JobStatus.RUNNING,
            actor_type="worker",
            lease_owner="worker-1",
            increment_attempt=True,
        )
        svc.transition_job_status(
            job_id=job_id,
            workspace_id=ws_id,
            target_status=JobStatus.FAILED,
            actor_type="worker",
            error_json={"message": "final error"},
        )

    retry_exhausted = client.post(f"/api/v1/jobs/{job_id}/retry", headers=dev_hdrs)
    assert retry_exhausted.status_code == 409

    # Create second job and safely cancel while queued
    c2 = client.post(
        f"/api/v1/integrations/{case_id}/jobs",
        headers=_headers(seeded_world["dev_token"], ws_id, idem="job-key-002"),
        json={"job_type": "dummy_noop"},
    )
    assert c2.status_code == 202
    job2_id = c2.json()["id"]
    cancelled = client.post(f"/api/v1/jobs/{job2_id}/cancel", headers=dev_hdrs)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert client.post(f"/api/v1/jobs/{job2_id}/cancel", headers=dev_hdrs).status_code == 409

    # Verify audit trail persisted and remains immutable to iap_app
    audit_resp = client.get(f"/api/v1/integrations/{case_id}/audit", headers=viewer_hdrs)
    event_types = {e["event_type"] for e in audit_resp.json()["items"]}
    assert {
        "job.created",
        "idempotency.conflict",
        "job.status_changed",
        "job.retried",
        "job.cancelled",
    }.issubset(event_types)

    with factory() as session:
        assert session.query(AuditEvent).count() >= 5
        with pytest.raises(ProgrammingError):
            session.execute(text("DELETE FROM audit_events"))
        session.rollback()


def test_concurrent_idempotent_job_creation_and_state_transition(
    m15_engines: tuple[Engine, Engine],
    seeded_world: dict[str, object],
) -> None:
    """Concurrent duplicate requests produce exactly 1 Job; concurrent transitions serialize."""
    app_engine, _ = m15_engines
    factory = sessionmaker(bind=app_engine, class_=Session, expire_on_commit=False)

    case_id = uuid.UUID(str(seeded_world["case_id"]))
    ws_id = uuid.UUID(str(seeded_world["ws_id"]))
    dev_id = uuid.UUID(str(seeded_world["dev_id"]))
    payload = JobCreateRequest(job_type=JobType.DUMMY_NOOP, payload_json={"batch": "concurrent"})

    def _create_concurrent(_idx: int) -> str:
        with factory() as session:
            _status, body, _replayed = JobService(session).create_job_idempotent(
                case_id=case_id,
                workspace_id=ws_id,
                actor_id=dev_id,
                endpoint=f"/api/v1/integrations/{case_id}/jobs",
                idempotency_key="concurrent-key-999",
                payload=payload,
            )
            return str(body["id"])

    with ThreadPoolExecutor(max_workers=6) as pool:
        returned_ids = list(pool.map(_create_concurrent, range(6)))

    assert len(set(returned_ids)) == 1
    with factory() as session:
        assert session.query(Job).filter_by(case_id=case_id).count() == 1

    # Concurrent transitions from intake -> docs_ingested: exactly 1 wins, rest raise ConflictError
    def _transition_concurrent(_idx: int) -> str:
        with factory() as session:
            try:
                WorkflowService(session).transition_case(
                    case_id=case_id,
                    workspace_id=ws_id,
                    target_state=WorkflowState.DOCS_INGESTED,
                    actor_id=dev_id,
                )
                return "ok"
            except ConflictError:
                return "conflict"

    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(_transition_concurrent, range(4)))

    assert outcomes.count("ok") == 1
    assert outcomes.count("conflict") == 3


def test_manual_workflow_api_cannot_bypass_execution_authorization(
    client: TestClient,
    m15_engines: tuple[Engine, Engine],
    seeded_world: dict[str, object],
) -> None:
    """POST /workflow/transitions must block manual jumps to executing or completed."""
    app_engine, _ = m15_engines
    factory = sessionmaker(bind=app_engine, class_=Session, expire_on_commit=False)

    ws_id = uuid.UUID(str(seeded_world["ws_id"]))
    case_id = uuid.UUID(str(seeded_world["case_id"]))
    dev_hdrs = _headers(seeded_world["dev_token"], ws_id)

    # Seed an approved IntegrationCase directly in DB to attempt manual bypass via API
    with factory() as session:
        case = session.get(IntegrationCase, case_id)
        assert case is not None
        case.status = WorkflowState.APPROVED.value
        case.current_stage = 7
        session.commit()

    wf_resp = client.get(f"/api/v1/integrations/{case_id}/workflow", headers=dev_hdrs)
    assert wf_resp.status_code == 200
    allowed_states = {entry["state"] for entry in wf_resp.json()["allowed_transitions"]}
    assert "executing" not in allowed_states
    assert "completed" not in allowed_states

    exec_bypass = client.post(
        f"/api/v1/integrations/{case_id}/workflow/transitions",
        headers=dev_hdrs,
        json={"target_state": "executing", "reason": "Try manual execution bypass"},
    )
    assert exec_bypass.status_code == 409

    comp_bypass = client.post(
        f"/api/v1/integrations/{case_id}/workflow/transitions",
        headers=dev_hdrs,
        json={"target_state": "completed", "reason": "Try manual completion bypass"},
    )
    assert comp_bypass.status_code == 409

    with factory() as session:
        refreshed = session.get(IntegrationCase, case_id)
        assert refreshed is not None
        assert refreshed.status == WorkflowState.APPROVED.value
        blocked_events = (
            session.query(AuditEvent)
            .filter_by(case_id=case_id, event_type="case.transition_blocked")
            .all()
        )
        assert len(blocked_events) >= 2
