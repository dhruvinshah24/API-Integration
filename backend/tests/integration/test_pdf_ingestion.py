"""PostgreSQL + ExecutionWorker integration tests for Milestone 2.2 PDF ingestion."""

from __future__ import annotations

import io
import os
import uuid
from collections.abc import Generator
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from PIL import Image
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
from tests.unit.test_pdf_parser import build_synthetic_pdf

pytestmark = pytest.mark.integration

_BACKEND_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def migrated_pdf_db_url() -> Generator[str, None, None]:
    """Ensure isolated iap_test_db is migrated through Milestone 2.2."""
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
def pdf_engines(migrated_pdf_db_url: str) -> Generator[tuple[Engine, Engine], None, None]:
    """Provide runtime app engine (`iap_app`) and cleanup engine on iap_test_db."""
    app_engine = create_db_engine(migrated_pdf_db_url, pool_size=8, max_overflow=8)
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
def pdf_world(
    pdf_engines: tuple[Engine, Engine],
    tmp_path: Path,
) -> dict[str, object]:
    """Seed users, workspaces, case, TestClient, and dedicated PDF settings."""
    app_engine, _ = pdf_engines
    session_factory: sessionmaker[Session] = create_session_factory(app_engine)
    storage_dir = tmp_path / "pdf_storage"
    # Distinct limits: 1 KiB OpenAPI limit vs 64 KiB PDF limit to prove separate bounds.
    test_settings = Settings(
        _env_file=None,
        app_env="test",
        storage_root=storage_dir,
        max_doc_upload_bytes=1_024,
        max_pdf_upload_bytes=65_536,
        max_pdf_pages=10,
        max_pdf_page_chars=20_000,
        max_pdf_total_chars=100_000,
        pdf_scanned_min_chars_per_page=20,
    )

    with session_factory() as session:
        dev = User(
            email="pdf-dev@test.local",
            hashed_password=hash_password("Pass!123"),
            full_name="PDF Dev",
        )
        viewer = User(
            email="pdf-viewer@test.local",
            hashed_password=hash_password("Pass!123"),
            full_name="PDF Viewer",
        )
        outsider = User(
            email="pdf-outsider@test.local",
            hashed_password=hash_password("Pass!123"),
            full_name="PDF Outsider",
        )
        session.add_all([dev, viewer, outsider])
        session.flush()

        ws_a = Workspace(name="PDF Alpha", slug="pdf-alpha", owner_id=dev.id)
        ws_b = Workspace(name="PDF Beta", slug="pdf-beta", owner_id=outsider.id)
        session.add_all([ws_a, ws_b])
        session.flush()

        session.add_all(
            [
                WorkspaceMember(workspace_id=ws_a.id, user_id=dev.id, role="developer"),
                WorkspaceMember(workspace_id=ws_a.id, user_id=viewer.id, role="viewer"),
                WorkspaceMember(workspace_id=ws_b.id, user_id=outsider.id, role="admin"),
            ]
        )
        case = IntegrationCase(
            workspace_id=ws_a.id,
            created_by=dev.id,
            title="PDF Provider Docs Case",
            goal="Ingest PDF documentation cleanly with page evidence.",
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
            "workspace_id": str(ws_a.id),
            "case_id": str(case.id),
            "dev_headers": {
                "Authorization": f"Bearer {dev_token}",
                "X-Workspace-Id": str(ws_a.id),
            },
            "viewer_headers": {
                "Authorization": f"Bearer {viewer_token}",
                "X-Workspace-Id": str(ws_a.id),
            },
            "outsider_headers": {
                "Authorization": f"Bearer {outsider_token}",
                "X-Workspace-Id": str(ws_b.id),
            },
        }


def test_pdf_upload_worker_page_evidence_fts_dedup_and_rbac(
    pdf_world: dict[str, object],
) -> None:
    client = pdf_world["client"]
    assert isinstance(client, TestClient)
    case_id = str(pdf_world["case_id"])
    storage_dir = pdf_world["storage_dir"]
    assert isinstance(storage_dir, Path)
    session_factory = pdf_world["session_factory"]
    assert isinstance(session_factory, sessionmaker)
    test_settings = pdf_world["settings"]
    assert isinstance(test_settings, Settings)
    dev_headers = pdf_world["dev_headers"]
    assert isinstance(dev_headers, dict)
    viewer_headers = pdf_world["viewer_headers"]
    assert isinstance(viewer_headers, dict)
    outsider_headers = pdf_world["outsider_headers"]
    assert isinstance(outsider_headers, dict)

    # Pad PDF > 1,024 bytes (`max_doc_upload_bytes`) while <= 65,536 (`max_pdf_upload_bytes`)
    pdf_bytes = build_synthetic_pdf(
        [
            "BT /F1 18 Tf 50 740 Td (Payment Gateway Authentication) Tj ET\n"
            + "\n".join(
                f"BT /F1 11 Tf 50 {700 - i * 16} Td "
                f"(Line {i}: Use X-Partner-Key header for requests.) Tj ET"
                for i in range(15)
            ),
            "BT /F1 18 Tf 50 740 Td (Webhooks Reference) Tj ET\n"
            "BT /F1 11 Tf 50 705 Td "
            "(Verify HMAC-SHA256 signature on invoice.paid webhook events.) Tj ET",
        ]
    )
    assert len(pdf_bytes) > 1_024

    # 1. RBAC, isolation, fake-extension & oversized checks
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/documentation",
            headers=viewer_headers,
            files={"file": ("api.pdf", pdf_bytes, "application/pdf")},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/documentation",
            headers=outsider_headers,
            files={"file": ("api.pdf", pdf_bytes, "application/pdf")},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/documentation",
            headers=dev_headers,
            files={"file": ("fake.pdf", b"<html>not really a pdf</html>", "application/pdf")},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/documentation",
            headers=dev_headers,
            files={"file": ("huge.pdf", b"%PDF-1.4\n" + (b"0" * 70_000), "application/pdf")},
        ).status_code
        == 422
    )

    # 2. Valid upload succeeds (>1 KiB proves PDF limit applies) and deduplicates on retry
    up1 = client.post(
        f"/api/v1/integrations/{case_id}/documentation",
        headers=dev_headers,
        files={"file": ("provider-docs.pdf", pdf_bytes, "application/pdf")},
    )
    assert up1.status_code == 201
    assert up1.headers["X-Document-Deduplicated"] == "false"
    assert up1.json()["source_type"] == "pdf"
    assert up1.json()["parse_status"] == "uploaded"

    up2 = client.post(
        f"/api/v1/integrations/{case_id}/documentation",
        headers=dev_headers,
        files={"file": ("duplicate.pdf", pdf_bytes, "application/pdf")},
    )
    assert up2.status_code == 201
    assert up2.headers["X-Document-Deduplicated"] == "true"
    assert up2.json()["id"] == up1.json()["id"]

    # 3. Enqueue analyse_docs & run ExecutionWorker
    job_resp = client.post(
        f"/api/v1/integrations/{case_id}/analyse-docs",
        headers={**dev_headers, "Idempotency-Key": "pdf-analyse-1"},
    )
    assert job_resp.status_code == 202
    job_id = job_resp.json()["id"]

    worker = ExecutionWorker(
        settings=test_settings,
        session_factory=session_factory,
        worker_id="pdf-worker-1",
    )
    summary = worker.run_once()
    assert summary["succeeded"] == 1

    # 4. Verify page evidence, FTS search, and honest workflow status (docs_ingested)
    job_data = client.get(f"/api/v1/jobs/{job_id}", headers=viewer_headers).json()
    assert job_data["status"] == "succeeded"
    assert job_data["result_json"]["service_spec_generated"] is False
    assert job_data["result_json"]["sections_indexed"] == 2

    docs_all = client.get(
        f"/api/v1/integrations/{case_id}/documentation",
        headers=viewer_headers,
    ).json()
    assert docs_all["sources"][0]["parse_status"] == "parsed"
    assert docs_all["total_sections"] == 2
    assert [s["page_number"] for s in docs_all["sections"]] == [1, 2]
    assert docs_all["sections"][0]["source_pointer_json"]["page_number"] == 1
    assert docs_all["sections"][1]["heading"] == "Webhooks Reference"

    fts_hit = client.get(
        f"/api/v1/integrations/{case_id}/documentation?q=HMAC-SHA256",
        headers=viewer_headers,
    ).json()
    assert fts_hit["total_sections"] == 1
    assert fts_hit["sections"][0]["page_number"] == 2

    # ServiceSpec is NOT falsely generated from PDF text alone
    spec_resp = client.get(
        f"/api/v1/integrations/{case_id}/service-spec",
        headers=viewer_headers,
    )
    assert spec_resp.status_code == 404
    case_data = client.get(f"/api/v1/integrations/{case_id}", headers=viewer_headers).json()
    assert case_data["status"] == "docs_ingested"


def test_worker_flags_scanned_pdf_and_fails_corrupted_pdf_permanently(
    pdf_world: dict[str, object],
) -> None:
    client = pdf_world["client"]
    assert isinstance(client, TestClient)
    case_id = str(pdf_world["case_id"])
    storage_dir = pdf_world["storage_dir"]
    assert isinstance(storage_dir, Path)
    session_factory = pdf_world["session_factory"]
    assert isinstance(session_factory, sessionmaker)
    test_settings = pdf_world["settings"]
    assert isinstance(test_settings, Settings)
    dev_headers = pdf_world["dev_headers"]
    assert isinstance(dev_headers, dict)

    # Image-only scanned PDF
    buf = io.BytesIO()
    Image.new("RGB", (300, 300), "white").save(buf, format="PDF")
    scanned_bytes = buf.getvalue()

    up_scan = client.post(
        f"/api/v1/integrations/{case_id}/documentation",
        headers=dev_headers,
        files={"file": ("scan.pdf", scanned_bytes, "application/pdf")},
    )
    assert up_scan.status_code == 201
    scan_source_id = uuid.UUID(up_scan.json()["id"])

    job_scan = client.post(
        f"/api/v1/integrations/{case_id}/analyse-docs",
        headers={**dev_headers, "Idempotency-Key": "pdf-scan-job"},
    )
    assert job_scan.status_code == 202

    worker = ExecutionWorker(
        settings=test_settings,
        session_factory=session_factory,
        worker_id="pdf-worker-2",
    )
    assert worker.run_once()["succeeded"] == 1

    with session_factory() as session:
        src = session.get(DocumentationSource, scan_source_id)
        assert src is not None
        assert src.parse_status == "needs_ocr_or_manual_review"
        assert any("needs_ocr_or_manual_review" in w for w in src.warnings_json)

    # Now upload an encrypted PDF -> worker fails permanently and records doc.parse_failed
    locked_pdf = build_synthetic_pdf(
        ["BT /F1 12 Tf 50 700 Td (Confidential) Tj ET"],
        encrypt_dict=True,
    )
    up_locked = client.post(
        f"/api/v1/integrations/{case_id}/documentation",
        headers=dev_headers,
        files={"file": ("locked.pdf", locked_pdf, "application/pdf")},
    )
    assert up_locked.status_code == 201
    locked_source_id = uuid.UUID(up_locked.json()["id"])

    job_locked = client.post(
        f"/api/v1/integrations/{case_id}/analyse-docs",
        headers={**dev_headers, "Idempotency-Key": "pdf-locked-job"},
    )
    assert job_locked.status_code == 202
    locked_job_id = uuid.UUID(job_locked.json()["id"])

    assert worker.run_once()["failed_or_requeued"] == 1

    with session_factory() as session:
        locked_src = session.get(DocumentationSource, locked_source_id)
        locked_job = session.get(Job, locked_job_id)
        events = list(
            session.execute(
                select(AuditEvent.event_type).where(AuditEvent.case_id == uuid.UUID(case_id))
            ).scalars()
        )
        assert locked_src is not None and locked_src.parse_status == "failed"
        assert locked_job is not None and locked_job.status == "failed"
        assert "doc.parse_failed" in events
