"""PostgreSQL + ExecutionWorker integration tests for Milestone 2.3 Postman ingestion."""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.core.config import Settings, get_settings
from app.core.security import create_access_token, hash_password
from app.db.models import (
    AuditEvent,
    DocumentationSource,
    IntegrationCase,
    Job,
    User,
    Workspace,
    WorkspaceMember,
)
from app.db.session import create_db_engine, create_session_factory, get_db
from app.main import create_app
from app.worker.runner import ExecutionWorker

pytestmark = pytest.mark.integration

_BACKEND_DIR = Path(__file__).resolve().parents[2]


def _sample_postman_bytes() -> bytes:
    payload: dict[str, Any] = {
        "info": {
            "_postman_id": "pm-ledger-v21",
            "name": "Ledger Postman Collection",
            "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
            "version": "1.5.0",
        },
        "auth": {
            "type": "bearer",
            "bearer": [{"key": "token", "value": "LIVE_POSTGRES_SECRET_TOKEN_98765"}],
        },
        "variable": [
            {"key": "baseUrl", "value": "https://api.ledger-pm.local/v1"},
            {"key": "apiKey", "value": "LIVE_POSTGRES_API_KEY_54321"},
        ],
        "event": [
            {
                "listen": "prerequest",
                "script": {"exec": ["console.log('SECRET_IN_SCRIPT_11223');"]},
            }
        ],
        "item": [
            {
                "name": "Invoices",
                "item": [
                    {
                        "name": "Create Invoice",
                        "request": {
                            "method": "POST",
                            "header": [
                                {"key": "Content-Type", "value": "application/json"},
                                {"key": "X-API-Key", "value": "HEADER_SECRET_33445"},
                            ],
                            "url": "{{baseUrl}}/invoices/:accountId?notify=true",
                            "body": {
                                "mode": "raw",
                                "raw": json.dumps(
                                    {
                                        "total_cents": 4900,
                                        "password": "BODY_SECRET_PASSWORD_77889",
                                    }
                                ),
                                "options": {"raw": {"language": "json"}},
                            },
                        },
                        "response": [
                            {
                                "name": "Created",
                                "code": 201,
                                "header": [{"key": "Content-Type", "value": "application/json"}],
                                "body": json.dumps({"invoice_id": "inv_42"}),
                            }
                        ],
                    }
                ],
            }
        ],
    }
    return json.dumps(payload).encode("utf-8")


@pytest.fixture(scope="module")
def migrated_pm_db_url() -> Generator[str, None, None]:
    """Ensure isolated iap_test_db is migrated to latest Phase 2.3 revision."""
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
def pm_engines(migrated_pm_db_url: str) -> Generator[tuple[Engine, Engine], None, None]:
    """Provide runtime engine and cleanup on isolated iap_test_db."""
    app_engine = create_db_engine(migrated_pm_db_url, pool_size=8, max_overflow=8)
    migrator_engine = create_db_engine(get_settings().test_migration_database_url)
    try:
        yield app_engine, migrator_engine
    finally:
        app_engine.dispose()
        migrator_engine.dispose()
        with create_db_engine(get_settings().test_migration_database_url).begin() as conn:
            conn.execute(
                text(
                    "TRUNCATE TABLE audit_events, service_specifications, "
                    "documentation_sections, documentation_sources, idempotency_keys, "
                    "jobs, integration_cases, workspace_members, workspaces, users CASCADE"
                )
            )


@pytest.fixture()
def pm_world(
    pm_engines: tuple[Engine, Engine],
    tmp_path: Path,
) -> dict[str, object]:
    """Seed users, workspaces, case, FastAPI TestClient, and storage root."""
    app_engine, _ = pm_engines
    session_factory: sessionmaker[Session] = create_session_factory(app_engine)
    storage_dir = tmp_path / "pm_storage"
    test_settings = Settings(
        _env_file=None,
        app_env="test",
        storage_root=storage_dir,
        max_doc_upload_bytes=16_384,
    )

    with session_factory() as session:
        dev = User(
            email="pm-dev@test.local",
            hashed_password=hash_password("Pass!123"),
            full_name="Postman Dev",
        )
        viewer = User(
            email="pm-viewer@test.local",
            hashed_password=hash_password("Pass!123"),
            full_name="Postman Viewer",
        )
        outsider = User(
            email="pm-outsider@test.local",
            hashed_password=hash_password("Pass!123"),
            full_name="Postman Outsider",
        )
        session.add_all([dev, viewer, outsider])
        session.flush()

        ws_alpha = Workspace(name="PM Alpha", slug="pm-alpha", owner_id=dev.id)
        ws_beta = Workspace(name="PM Beta", slug="pm-beta", owner_id=outsider.id)
        session.add_all([ws_alpha, ws_beta])
        session.flush()

        session.add_all(
            [
                WorkspaceMember(workspace_id=ws_alpha.id, user_id=dev.id, role="developer"),
                WorkspaceMember(workspace_id=ws_alpha.id, user_id=viewer.id, role="viewer"),
                WorkspaceMember(workspace_id=ws_beta.id, user_id=outsider.id, role="admin"),
            ]
        )
        case = IntegrationCase(
            workspace_id=ws_alpha.id,
            created_by=dev.id,
            title="Postman Ledger Integration",
            goal="Parse Postman collection safely into ServiceSpec.",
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

        app = create_app(test_settings)

        def _override_get_db() -> Generator[Session, None, None]:
            with session_factory() as db_sess:
                yield db_sess

        app.dependency_overrides[get_db] = _override_get_db
        app.dependency_overrides[get_settings] = lambda: test_settings

        return {
            "client": TestClient(app),
            "settings": test_settings,
            "session_factory": session_factory,
            "storage_dir": storage_dir,
            "workspace_id": str(ws_alpha.id),
            "case_id": str(case.id),
            "dev_headers": {
                "Authorization": f"Bearer {dev_token}",
                "X-Workspace-Id": str(ws_alpha.id),
            },
            "viewer_headers": {
                "Authorization": f"Bearer {viewer_token}",
                "X-Workspace-Id": str(ws_alpha.id),
            },
            "outsider_headers": {
                "Authorization": f"Bearer {outsider_token}",
                "X-Workspace-Id": str(ws_beta.id),
            },
        }


def test_postman_upload_dedup_worker_spec_fts_audit_and_redaction(
    pm_world: dict[str, object],
) -> None:
    client = pm_world["client"]
    assert isinstance(client, TestClient)
    case_id = str(pm_world["case_id"])
    ws_id = str(pm_world["workspace_id"])
    storage_dir = pm_world["storage_dir"]
    assert isinstance(storage_dir, Path)
    session_factory = pm_world["session_factory"]
    assert isinstance(session_factory, sessionmaker)
    test_settings = pm_world["settings"]
    assert isinstance(test_settings, Settings)
    dev_headers = pm_world["dev_headers"]
    assert isinstance(dev_headers, dict)
    viewer_headers = pm_world["viewer_headers"]
    assert isinstance(viewer_headers, dict)
    outsider_headers = pm_world["outsider_headers"]
    assert isinstance(outsider_headers, dict)

    pm_bytes = _sample_postman_bytes()

    # 1. RBAC & workspace isolation guards
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/documentation",
            headers=viewer_headers,
            files={"file": ("ledger.postman_collection.json", pm_bytes, "application/json")},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/documentation",
            headers=outsider_headers,
            files={"file": ("ledger.postman_collection.json", pm_bytes, "application/json")},
        ).status_code
        == 404
    )

    # 2. Upload & deduplication
    up1 = client.post(
        f"/api/v1/integrations/{case_id}/documentation",
        headers=dev_headers,
        files={"file": ("ledger.postman_collection.json", pm_bytes, "application/json")},
    )
    assert up1.status_code == 201
    assert up1.headers["X-Document-Deduplicated"] == "false"
    src_body = up1.json()
    assert src_body["source_type"] == "postman_collection"
    assert (storage_dir / "workspaces" / ws_id / "docs" / src_body["content_sha256"]).is_file()

    up2 = client.post(
        f"/api/v1/integrations/{case_id}/documentation",
        headers=dev_headers,
        files={"file": ("ledger-dup.postman_collection.json", pm_bytes, "application/json")},
    )
    assert up2.status_code == 201
    assert up2.headers["X-Document-Deduplicated"] == "true"
    assert up2.json()["id"] == src_body["id"]

    # 3. Idempotent analyse-docs dispatch
    idem_headers = {**dev_headers, "Idempotency-Key": "pm-analyse-1"}
    job1 = client.post(f"/api/v1/integrations/{case_id}/analyse-docs", headers=idem_headers)
    assert job1.status_code == 202
    assert job1.headers["X-Idempotency-Replayed"] == "false"
    job_id = job1.json()["id"]

    job2 = client.post(f"/api/v1/integrations/{case_id}/analyse-docs", headers=idem_headers)
    assert job2.status_code == 202
    assert job2.headers["X-Idempotency-Replayed"] == "true"
    assert job2.json()["id"] == job_id

    # 4. Run ExecutionWorker
    worker = ExecutionWorker(
        settings=test_settings,
        session_factory=session_factory,
        worker_id="pm-worker-1",
    )
    summary = worker.run_once()
    assert summary["succeeded"] == 1

    # 5. Verify source, sections FTS, ServiceSpec evidence, workflow transition & zero leaks
    docs_resp = client.get(
        f"/api/v1/integrations/{case_id}/documentation",
        params={"q": "Create Invoice"},
        headers=viewer_headers,
    )
    assert docs_resp.status_code == 200
    docs_json = docs_resp.json()
    assert docs_json["sources"][0]["parse_status"] == "parsed"
    assert docs_json["total_sections"] == 1
    sec = docs_json["sections"][0]
    assert sec["source_pointer_json"]["schema_path"] == "item[0].item[0].request"
    assert sec["source_pointer_json"]["format"] == "postman_collection"

    spec_resp = client.get(
        f"/api/v1/integrations/{case_id}/service-spec",
        headers=viewer_headers,
    )
    assert spec_resp.status_code == 200
    spec = spec_resp.json()["spec_json"]
    assert spec["title"] == "Ledger Postman Collection"
    assert spec["base_urls"][0]["url"] == "https://api.ledger-pm.local/v1"
    assert spec["auth_schemes"][0]["name"] == "BearerAuth"
    ep = spec["endpoints"][0]
    assert ep["method"] == "POST"
    assert ep["path"] == "/invoices/{accountId}"
    assert ep["evidence"][0]["schema_path"] == "item[0].item[0].request"
    assert ep["evidence"][0]["heading"] == "Invoices / Create Invoice"

    case_resp = client.get(f"/api/v1/integrations/{case_id}", headers=viewer_headers)
    assert case_resp.json()["status"] == "spec_ready"

    # Confirm viewer can see audit trail and no raw secrets exist anywhere in DB API outputs
    audit_resp = client.get(f"/api/v1/integrations/{case_id}/audit", headers=viewer_headers)
    assert audit_resp.status_code == 200
    event_types = {ev["event_type"] for ev in audit_resp.json()["items"]}
    assert {
        "doc.uploaded",
        "doc.upload_deduplicated",
        "doc.parsed",
        "spec.generated",
        "case.state_transitioned",
    }.issubset(event_types)

    combined_outputs = "\n".join(
        [
            docs_resp.text,
            spec_resp.text,
            audit_resp.text,
        ]
    )
    for secret in (
        "LIVE_POSTGRES_SECRET_TOKEN_98765",
        "LIVE_POSTGRES_API_KEY_54321",
        "SECRET_IN_SCRIPT_11223",
        "HEADER_SECRET_33445",
        "BODY_SECRET_PASSWORD_77889",
    ):
        assert secret not in combined_outputs

    # Also verify raw AuditEvent and DocumentationSource DB rows directly
    with session_factory() as session:
        case_uuid = uuid.UUID(case_id)
        src_row = session.execute(
            select(DocumentationSource).where(DocumentationSource.case_id == case_uuid)
        ).scalar_one()
        assert src_row.parse_status == "parsed"
        events = list(
            session.execute(
                select(AuditEvent).where(AuditEvent.case_id == case_uuid)
            ).scalars()
        )
        assert len(events) >= 5
        jobs = list(session.execute(select(Job).where(Job.case_id == case_uuid)).scalars())
        assert jobs[0].status == "succeeded"


def test_postman_rejects_oversized_and_unsupported_collections(
    pm_world: dict[str, object],
) -> None:
    client = pm_world["client"]
    assert isinstance(client, TestClient)
    case_id = str(pm_world["case_id"])
    dev_headers = pm_world["dev_headers"]
    assert isinstance(dev_headers, dict)

    oversized_bytes = b"{" + b" " * 20_000 + b"}"
    oversized = client.post(
        f"/api/v1/integrations/{case_id}/documentation",
        headers=dev_headers,
        files={"file": ("huge.postman_collection.json", oversized_bytes, "application/json")},
    )
    assert oversized.status_code == 422

    unsupported = {
        "info": {
            "name": "Unsupported v1",
            "schema": "https://schema.getpostman.com/json/collection/v1.0.0/collection.json",
        },
        "item": [],
    }
    bad_ver = client.post(
        f"/api/v1/integrations/{case_id}/documentation",
        headers=dev_headers,
        files={
            "file": (
                "v1.postman_collection.json",
                json.dumps(unsupported).encode("utf-8"),
                "application/json",
            )
        },
    )
    assert bad_ver.status_code == 422
    assert "Unsupported Postman collection schema" in bad_ver.json()["detail"]
