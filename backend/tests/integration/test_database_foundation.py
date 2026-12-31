"""PostgreSQL, Alembic migration, constraint, and audit-permission integration tests.

All destructive migration and write tests target the isolated test database
(`TEST_MIGRATION_DATABASE_URL` / `TEST_DATABASE_URL`), never the dev database.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Generator
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.core.config import get_settings
from app.db.models import (
    AuditEvent,
    IdempotencyKey,
    IntegrationCase,
    Job,
    User,
    Workspace,
    WorkspaceMember,
)
from app.db.session import create_db_engine, create_session_factory

pytestmark = pytest.mark.integration

_BACKEND_DIR = Path(__file__).resolve().parents[2]


def _alembic_config(migration_url: str) -> Config:
    cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    os.environ["ALEMBIC_DATABASE_URL"] = migration_url
    return cfg


@pytest.fixture(scope="module")
def test_migration_url() -> str:
    """Return isolated test migration URL and ensure Alembic runs against it."""
    url = get_settings().test_migration_database_url
    assert "iap_test_db" in url, "Integration tests must target isolated iap_test_db"
    return url


@pytest.fixture(scope="module")
def migrated_test_db(test_migration_url: str) -> Generator[str, None, None]:
    """Reset test DB via downgrade/upgrade and ensure clean migrated state."""
    cfg = _alembic_config(test_migration_url)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    try:
        yield test_migration_url
    finally:
        os.environ.pop("ALEMBIC_DATABASE_URL", None)


@pytest.fixture()
def migrator_engine(migrated_test_db: str) -> Generator[Engine, None, None]:
    """Engine authenticated as schema owner/migrator for isolated test cleanup."""
    engine = create_db_engine(migrated_test_db)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def app_engine(migrated_test_db: str) -> Generator[Engine, None, None]:
    """Engine authenticated as restricted application DB role (`iap_app`)."""
    del migrated_test_db
    url = get_settings().test_database_url
    assert "iap_test_db" in url
    engine = create_db_engine(url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def app_session(
    app_engine: Engine,
    migrator_engine: Engine,
) -> Generator[Session, None, None]:
    """Provide an isolated session using the restricted app role, cleaning tables after."""
    factory: sessionmaker[Session] = create_session_factory(app_engine)
    session = factory()
    try:
        yield session
    finally:
        session.rollback()
        session.close()
        with migrator_engine.begin() as conn:
            conn.execute(
                text(
                    "TRUNCATE TABLE audit_events, idempotency_keys, jobs, "
                    "integration_cases, workspace_members, workspaces, users CASCADE"
                )
            )


def test_postgres_connectivity_and_schema(app_engine: Engine) -> None:
    """Application role connects to PostgreSQL and sees all 7 Phase 1 tables."""
    with app_engine.connect() as conn:
        scalar: int = conn.execute(text("SELECT 1")).scalar_one()
        assert scalar == 1

    table_names = set(inspect(app_engine).get_table_names())
    assert {
        "users",
        "workspaces",
        "workspace_members",
        "integration_cases",
        "jobs",
        "idempotency_keys",
        "audit_events",
        "alembic_version",
    }.issubset(table_names)


def test_migration_downgrade_and_reupgrade(test_migration_url: str) -> None:
    """Alembic cleanly downgrades to base, leaves no app tables, and re-upgrades to head."""
    cfg = _alembic_config(test_migration_url)
    command.downgrade(cfg, "base")

    engine = create_db_engine(test_migration_url)
    try:
        remaining = set(inspect(engine).get_table_names()) - {"alembic_version"}
        assert remaining == set()
    finally:
        engine.dispose()

    command.upgrade(cfg, "head")

    engine = create_db_engine(test_migration_url)
    try:
        upgraded = set(inspect(engine).get_table_names())
        assert {
            "users",
            "workspaces",
            "workspace_members",
            "integration_cases",
            "jobs",
            "idempotency_keys",
            "audit_events",
        }.issubset(upgraded)
    finally:
        engine.dispose()
        os.environ.pop("ALEMBIC_DATABASE_URL", None)


def test_model_relationships_and_constraints(app_session: Session) -> None:
    """Verify relationships, unique constraints, and check constraints across Phase 1 models."""
    user = User(
        email="dev@example.com",
        hashed_password="argon2-placeholder-hash",
        full_name="Dev User",
    )
    app_session.add(user)
    app_session.flush()

    workspace = Workspace(name="Core Workspace", slug="core-ws", owner_id=user.id)
    app_session.add(workspace)
    app_session.flush()

    membership = WorkspaceMember(workspace_id=workspace.id, user_id=user.id, role="developer")
    case = IntegrationCase(
        workspace_id=workspace.id,
        created_by=user.id,
        title="Mock OCR Integration",
        goal="Integrate sample OCR service",
        constraints_json={"python_version": "3.12"},
    )
    app_session.add_all([membership, case])
    app_session.flush()

    job = Job(
        case_id=case.id,
        created_by=user.id,
        job_type="dummy_echo",
        payload_json={"step": 1},
    )
    idem = IdempotencyKey(
        idempotency_key="req-001",
        user_id=user.id,
        endpoint="/api/v1/integrations/123/dummy-jobs",
        request_hash="a" * 64,
        response_status=202,
        response_body_json={"job_id": str(job.id)},
    )
    app_session.add_all([job, idem])
    app_session.commit()

    # Reload via relationships and verify mutable UPDATE works for app role
    loaded_case = app_session.get(IntegrationCase, case.id)
    assert loaded_case is not None
    assert loaded_case.workspace.slug == "core-ws"
    assert loaded_case.creator.email == "dev@example.com"
    assert len(loaded_case.jobs) == 1

    loaded_case.title = "Mock OCR Integration (Updated)"
    app_session.commit()
    app_session.refresh(loaded_case)
    assert loaded_case.title == "Mock OCR Integration (Updated)"

    # Role CHECK constraint rejects invalid role
    other_user = User(
        email="other@example.com",
        hashed_password="hash",
        full_name="Other User",
    )
    app_session.add(other_user)
    app_session.flush()

    app_session.add(
        WorkspaceMember(workspace_id=workspace.id, user_id=other_user.id, role="superadmin")
    )
    with pytest.raises(IntegrityError):
        app_session.flush()
    app_session.rollback()

    # Duplicate email fails unique constraint
    app_session.add(User(email="dev@example.com", hashed_password="h", full_name="Dup"))
    with pytest.raises(IntegrityError):
        app_session.flush()
    app_session.rollback()


def test_audit_events_insert_select_allowed_and_update_delete_rejected(
    app_session: Session,
) -> None:
    """App DB role can INSERT/SELECT audit_events, but UPDATE/DELETE/TRUNCATE are denied."""
    event_id = uuid.uuid4()
    event = AuditEvent(
        id=event_id,
        actor_type="system",
        event_type="db.foundation.verified",
        resource_type="audit_events",
        resource_id=str(event_id),
        details_json={"check": "append_only"},
        correlation_id="corr-123",
    )
    app_session.add(event)
    app_session.commit()

    fetched = app_session.get(AuditEvent, event_id)
    assert fetched is not None
    assert fetched.event_type == "db.foundation.verified"

    with pytest.raises(ProgrammingError):
        app_session.execute(
            text("UPDATE audit_events SET event_type = 'tampered' WHERE id = :id"),
            {"id": event_id},
        )
    app_session.rollback()

    with pytest.raises(ProgrammingError):
        app_session.execute(
            text("DELETE FROM audit_events WHERE id = :id"),
            {"id": event_id},
        )
    app_session.rollback()

    with pytest.raises(ProgrammingError):
        app_session.execute(text("TRUNCATE TABLE audit_events"))
    app_session.rollback()


def test_app_role_cannot_create_or_drop_tables(app_engine: Engine) -> None:
    """Restricted application DB role cannot alter schema or drop audit_events."""
    with app_engine.connect() as conn:
        with pytest.raises(ProgrammingError):
            conn.execute(text("CREATE TABLE unauthorized_table (id INT)"))
        conn.rollback()

        with pytest.raises(ProgrammingError):
            conn.execute(text("DROP TABLE audit_events"))
        conn.rollback()
