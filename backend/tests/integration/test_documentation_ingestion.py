"""PostgreSQL + ExecutionWorker integration tests for Milestone 2.1 documentation pipeline."""

from __future__ import annotations

import os
import uuid
from collections.abc import Generator
from pathlib import Path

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

_SAMPLE_OPENAPI_YAML = b"""
openapi: 3.0.3
info:
  title: Billing Ledger API
  version: "2.1.0"
servers:
  - url: https://api.billing-mock.local/v2
    description: Production mock endpoint
security:
  - BearerAuth: []
components:
  securitySchemes:
    BearerAuth:
      type: http
      scheme: bearer
      bearerFormat: JWT
  schemas:
    ChargeInput:
      type: object
      required: [amount]
      properties:
        amount:
          type: integer
paths:
  /charges:
    post:
      operationId: createLedgerCharge
      summary: Create an idempotent charge entry
      requestBody:
        required: true
        content:
          application/json:
            schema:
              $ref: "#/components/schemas/ChargeInput"
      responses:
        "201":
          description: Created
        "400":
          description: Bad request
"""


@pytest.fixture(scope="module")
def migrated_p2_db_url() -> Generator[str, None, None]:
    """Ensure isolated iap_test_db is upgraded to latest Phase 2 revision."""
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
def p2_engines(migrated_p2_db_url: str) -> Generator[tuple[Engine, Engine], None, None]:
    """Provide runtime app engine (`iap_app`) and cleanup engine on iap_test_db."""
    app_engine = create_db_engine(migrated_p2_db_url, pool_size=8, max_overflow=8)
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
def p2_world(
    p2_engines: tuple[Engine, Engine],
    tmp_path: Path,
) -> dict[str, object]:
    """Seed users, workspaces, case, FastAPI TestClient, and isolated storage_root."""
    app_engine, _ = p2_engines
    session_factory: sessionmaker[Session] = create_session_factory(app_engine)
    storage_dir = tmp_path / "doc_storage"
    test_settings = Settings(
        _env_file=None,
        app_env="test",
        storage_root=storage_dir,
        max_doc_upload_bytes=10_240,
    )

    with session_factory() as session:
        dev = User(
            email="p2-dev@test.local",
            hashed_password=hash_password("Pass!123"),
            full_name="Phase2 Dev",
        )
        viewer = User(
            email="p2-viewer@test.local",
            hashed_password=hash_password("Pass!123"),
            full_name="Phase2 Viewer",
        )
        outsider = User(
            email="p2-outsider@test.local",
            hashed_password=hash_password("Pass!123"),
            full_name="Phase2 Outsider",
        )
        session.add_all([dev, viewer, outsider])
        session.flush()

        ws_alpha = Workspace(name="Alpha", slug="p2-alpha", owner_id=dev.id)
        ws_beta = Workspace(name="Beta", slug="p2-beta", owner_id=outsider.id)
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
            title="Billing Ledger Integration",
            goal="Integrate Billing Ledger API safely.",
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
            "outsider_ws_id": str(ws_beta.id),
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


def test_upload_dedup_worker_parse_fts_and_service_spec_e2e(p2_world: dict[str, object]) -> None:
    client = p2_world["client"]
    assert isinstance(client, TestClient)
    case_id = str(p2_world["case_id"])
    ws_id = str(p2_world["workspace_id"])
    storage_dir = p2_world["storage_dir"]
    assert isinstance(storage_dir, Path)
    session_factory = p2_world["session_factory"]
    assert isinstance(session_factory, sessionmaker)
    test_settings = p2_world["settings"]
    assert isinstance(test_settings, Settings)
    dev_headers = p2_world["dev_headers"]
    assert isinstance(dev_headers, dict)
    viewer_headers = p2_world["viewer_headers"]
    assert isinstance(viewer_headers, dict)
    outsider_headers = p2_world["outsider_headers"]
    assert isinstance(outsider_headers, dict)

    # 1. RBAC & validation guards
    viewer_upload = client.post(
        f"/api/v1/integrations/{case_id}/documentation",
        headers=viewer_headers,
        files={"file": ("ledger.yaml", _SAMPLE_OPENAPI_YAML, "application/yaml")},
    )
    assert viewer_upload.status_code == 403

    outsider_upload = client.post(
        f"/api/v1/integrations/{case_id}/documentation",
        headers=outsider_headers,
        files={"file": ("ledger.yaml", _SAMPLE_OPENAPI_YAML, "application/yaml")},
    )
    assert outsider_upload.status_code == 404

    oversized = client.post(
        f"/api/v1/integrations/{case_id}/documentation",
        headers=dev_headers,
        files={"file": ("big.yaml", b"x" * 11_000, "application/yaml")},
    )
    assert oversized.status_code == 422

    # 2. Valid OpenAPI YAML upload with path traversal filename sanitized
    up1 = client.post(
        f"/api/v1/integrations/{case_id}/documentation",
        headers=dev_headers,
        files={"file": ("../../evil/ledger.yaml", _SAMPLE_OPENAPI_YAML, "application/yaml")},
    )
    assert up1.status_code == 201
    assert up1.headers["X-Document-Deduplicated"] == "false"
    body1 = up1.json()
    assert body1["original_filename"] == "ledger.yaml"
    assert body1["source_type"] == "openapi_yaml"
    assert "storage_rel_path" not in body1
    digest = body1["content_sha256"]
    assert (storage_dir / "workspaces" / ws_id / "docs" / digest).is_file()

    # 3. Duplicate upload deduplicates cleanly
    up2 = client.post(
        f"/api/v1/integrations/{case_id}/documentation",
        headers=dev_headers,
        files={"file": ("ledger-copy.yaml", _SAMPLE_OPENAPI_YAML, "application/yaml")},
    )
    assert up2.status_code == 201
    assert up2.headers["X-Document-Deduplicated"] == "true"
    assert up2.json()["id"] == body1["id"]

    # 4. Trigger analyse-docs idempotently
    missing_key = client.post(
        f"/api/v1/integrations/{case_id}/analyse-docs",
        headers=dev_headers,
    )
    assert missing_key.status_code == 422

    idem_headers = {**dev_headers, "Idempotency-Key": "analyse-req-1"}
    job_resp1 = client.post(f"/api/v1/integrations/{case_id}/analyse-docs", headers=idem_headers)
    assert job_resp1.status_code == 202
    assert job_resp1.headers["X-Idempotency-Replayed"] == "false"
    job_id = job_resp1.json()["id"]
    assert job_resp1.json()["job_type"] == "analyse_docs"

    job_resp2 = client.post(f"/api/v1/integrations/{case_id}/analyse-docs", headers=idem_headers)
    assert job_resp2.status_code == 202
    assert job_resp2.headers["X-Idempotency-Replayed"] == "true"
    assert job_resp2.json()["id"] == job_id

    # 5. Execute worker cycle
    worker = ExecutionWorker(
        settings=test_settings,
        session_factory=session_factory,
        worker_id="p2-worker-1",
    )
    summary = worker.run_once()
    assert summary["succeeded"] == 1

    # 6. Verify job result, documentation sections FTS search, ServiceSpec, and workflow state
    job_status = client.get(f"/api/v1/jobs/{job_id}", headers=viewer_headers)
    assert job_status.status_code == 200
    assert job_status.json()["status"] == "succeeded"
    assert job_status.json()["result_json"]["endpoints_count"] == 1

    docs_search = client.get(
        f"/api/v1/integrations/{case_id}/documentation?q=createLedgerCharge",
        headers=viewer_headers,
    )
    assert docs_search.status_code == 200
    docs_json = docs_search.json()
    assert docs_json["sources"][0]["parse_status"] == "parsed"
    assert docs_json["total_sections"] == 1
    assert docs_json["sections"][0]["section_key"] == "paths./charges.post"

    spec_resp = client.get(f"/api/v1/integrations/{case_id}/service-spec", headers=viewer_headers)
    assert spec_resp.status_code == 200
    spec_data = spec_resp.json()
    assert spec_data["version"] == 1
    assert spec_data["spec_json"]["title"] == "Billing Ledger API"
    assert spec_data["spec_json"]["precedence_rule"] == "OpenAPI > Postman > Markdown > HTML > PDF"
    src_sum = spec_data["spec_json"]["source_summary"][0]
    assert src_sum["endpoints_count"] == 1
    assert src_sum["auth_schemes_count"] == 1
    assert spec_data["spec_json"]["auth_schemes"][0]["name"] == "BearerAuth"
    assert spec_data["spec_json"]["endpoints"][0]["operation_id"] == "createLedgerCharge"
    assert (
        spec_data["spec_json"]["endpoints"][0]["evidence"][0]["schema_path"]
        == "paths./charges.post"
    )

    case_resp = client.get(f"/api/v1/integrations/{case_id}", headers=viewer_headers)
    assert case_resp.status_code == 200
    assert case_resp.json()["status"] == "spec_ready"
    assert case_resp.json()["current_stage"] == 3

    with session_factory() as session:
        event_types = list(
            session.execute(
                select(AuditEvent.event_type).where(AuditEvent.case_id == uuid.UUID(case_id))
            ).scalars()
        )
    assert "doc.uploaded" in event_types
    assert "doc.parsed" in event_types
    assert "spec.generated" in event_types
    assert "case.state_transitioned" in event_types
    assert "job.succeeded" in event_types


def test_worker_marks_source_failed_permanently_when_blob_is_corrupted(
    p2_world: dict[str, object],
) -> None:
    client = p2_world["client"]
    assert isinstance(client, TestClient)
    case_id = str(p2_world["case_id"])
    storage_dir = p2_world["storage_dir"]
    assert isinstance(storage_dir, Path)
    session_factory = p2_world["session_factory"]
    assert isinstance(session_factory, sessionmaker)
    test_settings = p2_world["settings"]
    assert isinstance(test_settings, Settings)
    dev_headers = p2_world["dev_headers"]
    assert isinstance(dev_headers, dict)

    up = client.post(
        f"/api/v1/integrations/{case_id}/documentation",
        headers=dev_headers,
        files={"file": ("ledger.yaml", _SAMPLE_OPENAPI_YAML, "application/yaml")},
    )
    assert up.status_code == 201
    source_id = uuid.UUID(up.json()["id"])

    # Simulate tampered/corrupted disk artifact before worker runs
    with session_factory() as session:
        src = session.get(DocumentationSource, source_id)
        assert src is not None
        (storage_dir / src.storage_rel_path).write_bytes(b"not valid: [unclosed yaml")

    job_resp = client.post(
        f"/api/v1/integrations/{case_id}/analyse-docs",
        headers={**dev_headers, "Idempotency-Key": "corrupt-test-1"},
    )
    assert job_resp.status_code == 202
    job_id = uuid.UUID(job_resp.json()["id"])

    worker = ExecutionWorker(
        settings=test_settings,
        session_factory=session_factory,
        worker_id="p2-worker-corrupt",
    )
    summary = worker.run_once()
    assert summary["failed_or_requeued"] == 1

    with session_factory() as session:
        src_after = session.get(DocumentationSource, source_id)
        job_after = session.get(Job, job_id)
        assert src_after is not None and src_after.parse_status == "failed"
        assert job_after is not None and job_after.status == "failed"


def test_worker_partial_success_preserves_valid_sources_when_one_source_fails(
    p2_world: dict[str, object],
) -> None:
    client = p2_world["client"]
    assert isinstance(client, TestClient)
    case_id = str(p2_world["case_id"])
    storage_dir = p2_world["storage_dir"]
    assert isinstance(storage_dir, Path)
    session_factory = p2_world["session_factory"]
    assert isinstance(session_factory, sessionmaker)
    test_settings = p2_world["settings"]
    assert isinstance(test_settings, Settings)
    dev_headers = p2_world["dev_headers"]
    assert isinstance(dev_headers, dict)

    up_ok = client.post(
        f"/api/v1/integrations/{case_id}/documentation",
        headers=dev_headers,
        files={"file": ("ledger.yaml", _SAMPLE_OPENAPI_YAML, "application/yaml")},
    )
    assert up_ok.status_code == 201
    ok_source_id = uuid.UUID(up_ok.json()["id"])

    up_bad = client.post(
        f"/api/v1/integrations/{case_id}/documentation",
        headers=dev_headers,
        files={
            "file": (
                "broken.yaml",
                b"openapi: '3.0.3'\ninfo:\n  title: BrokenTemp\n  version: '1.0.0'\npaths: {}\n",
                "application/yaml",
            )
        },
    )
    assert up_bad.status_code == 201
    bad_source_id = uuid.UUID(up_bad.json()["id"])

    # Corrupt the second uploaded artifact so it fails in worker execution alongside healthy source.
    with session_factory() as session:
        bad_src = session.get(DocumentationSource, bad_source_id)
        assert bad_src is not None
        (storage_dir / bad_src.storage_rel_path).write_bytes(b"corrupted: [unclosed")

    job_resp = client.post(
        f"/api/v1/integrations/{case_id}/analyse-docs",
        headers={**dev_headers, "Idempotency-Key": "partial-success-test-1"},
    )
    assert job_resp.status_code == 202
    job_id = uuid.UUID(job_resp.json()["id"])

    worker = ExecutionWorker(
        settings=test_settings,
        session_factory=session_factory,
        worker_id="p2-worker-partial",
    )
    summary = worker.run_once()
    assert summary["succeeded"] == 1

    with session_factory() as session:
        ok_after = session.get(DocumentationSource, ok_source_id)
        bad_after = session.get(DocumentationSource, bad_source_id)
        job_after = session.get(Job, job_id)
        assert ok_after is not None and ok_after.parse_status == "parsed"
        assert bad_after is not None and bad_after.parse_status == "failed"
        assert bad_after.parse_error_json and bad_after.parse_error_json.get("message")
        assert job_after is not None and job_after.status == "succeeded"
        assert job_after.result_json["sources_parsed"] == 1
        assert job_after.result_json["failed_sources_count"] == 1

    spec_resp = client.get(f"/api/v1/integrations/{case_id}/service-spec", headers=dev_headers)
    assert spec_resp.status_code == 200
    spec_data = spec_resp.json()["spec_json"]
    assert len(spec_data["endpoints"]) >= 1
    assert any("broken.yaml" in w for w in spec_data["extraction_warnings"])
