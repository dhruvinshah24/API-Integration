"""PostgreSQL + ExecutionWorker integration tests for Milestone 2.4 MD/HTML/URL flows."""

from __future__ import annotations

import os
import socket
import uuid
from collections.abc import Generator
from pathlib import Path
from typing import Any

import httpx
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
    User,
    Workspace,
    WorkspaceMember,
)
from app.db.session import create_db_engine, create_session_factory, get_db
from app.main import create_app
from app.services.ingestion import url_fetcher
from app.worker.runner import ExecutionWorker

pytestmark = pytest.mark.integration

_BACKEND_DIR = Path(__file__).resolve().parents[2]

_SAMPLE_MARKDOWN = b"""# Partner Shipping API

Overview of shipping webhooks.

## Authentication

Pass `Authorization: Bearer <token>` on every call.

| Header | Required |
| --- | --- |
| Authorization | Yes |

```http
POST /v1/shipments HTTP/1.1
```
"""

_SAMPLE_HTML = b"""<!DOCTYPE html>
<html>
  <head>
    <title>Shipping Webhooks Reference</title>
    <script>alert('unsafe');</script>
  </head>
  <body>
    <iframe src="https://evil.example"></iframe>
    <section id="webhook-events">
      <h2>Webhook Signature Verification</h2>
      <p>Verify the X-Webhook-Signature HMAC header on POST /webhooks/shipping.</p>
      <pre><code class="language-json">{"event": "shipment.created"}</code></pre>
    </section>
  </body>
</html>
"""


@pytest.fixture(scope="module")
def migrated_m24_db_url() -> Generator[str, None, None]:
    """Ensure isolated iap_test_db is upgraded to latest Milestone 2.4 revision."""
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
def m24_engines(migrated_m24_db_url: str) -> Generator[tuple[Engine, Engine], None, None]:
    """Provide runtime engine and cleanup on isolated iap_test_db."""
    app_engine = create_db_engine(migrated_m24_db_url, pool_size=8, max_overflow=8)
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
def m24_world(
    m24_engines: tuple[Engine, Engine],
    tmp_path: Path,
) -> dict[str, object]:
    """Seed users, workspaces, case, TestClient, and storage root."""
    app_engine, _ = m24_engines
    session_factory: sessionmaker[Session] = create_session_factory(app_engine)
    storage_dir = tmp_path / "m24_storage"
    test_settings = Settings(
        _env_file=None,
        app_env="test",
        storage_root=storage_dir,
        max_doc_upload_bytes=16_384,
        url_fetch_max_bytes=16_384,
    )

    with session_factory() as session:
        dev = User(
            email="m24-dev@test.local",
            hashed_password=hash_password("Pass!123"),
            full_name="M24 Dev",
        )
        viewer = User(
            email="m24-viewer@test.local",
            hashed_password=hash_password("Pass!123"),
            full_name="M24 Viewer",
        )
        outsider = User(
            email="m24-outsider@test.local",
            hashed_password=hash_password("Pass!123"),
            full_name="M24 Outsider",
        )
        session.add_all([dev, viewer, outsider])
        session.flush()

        ws_alpha = Workspace(name="M24 Alpha", slug="m24-alpha", owner_id=dev.id)
        ws_beta = Workspace(name="M24 Beta", slug="m24-beta", owner_id=outsider.id)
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
            title="Shipping Docs Bundle",
            goal="Ingest Markdown, HTML, and HTTPS docs safely.",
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


def test_markdown_html_and_safe_url_ingestion_worker_fts_rbac_and_audit(
    m24_world: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = m24_world["client"]
    assert isinstance(client, TestClient)
    case_id = str(m24_world["case_id"])
    storage_dir = m24_world["storage_dir"]
    assert isinstance(storage_dir, Path)
    session_factory = m24_world["session_factory"]
    assert isinstance(session_factory, sessionmaker)
    test_settings = m24_world["settings"]
    assert isinstance(test_settings, Settings)
    dev_headers = m24_world["dev_headers"]
    assert isinstance(dev_headers, dict)
    viewer_headers = m24_world["viewer_headers"]
    assert isinstance(viewer_headers, dict)
    outsider_headers = m24_world["outsider_headers"]
    assert isinstance(outsider_headers, dict)

    # 1. RBAC & SSRF guards on URL endpoint
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/documentation/url",
            headers=viewer_headers,
            json={"url": "https://docs.shipping.example/guide.md"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/documentation/url",
            headers=outsider_headers,
            json={"url": "https://docs.shipping.example/guide.md"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/documentation/url",
            headers=dev_headers,
            json={"url": "https://169.254.169.254/latest/meta-data/"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/documentation/url",
            headers=dev_headers,
            json={"url": "http://docs.shipping.example/guide.md"},
        ).status_code
        == 422
    )

    # 2. Upload Markdown directly
    up_md = client.post(
        f"/api/v1/integrations/{case_id}/documentation",
        headers=dev_headers,
        files={"file": ("shipping.md", _SAMPLE_MARKDOWN, "text/markdown")},
    )
    assert up_md.status_code == 201
    assert up_md.json()["source_type"] == "markdown"
    assert up_md.json()["origin_kind"] == "upload"

    # 3. Fetch HTML safely over mocked pinned public HTTPS transport (zero real network I/O)
    def _fake_dns(_host: str, _port: int, **_kw: Any) -> list[tuple[Any, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 443))]

    def _fake_transport(_pins: dict[str, str], _ct: float, _rt: float) -> httpx.BaseTransport:
        return httpx.MockTransport(
            lambda _req: httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                content=_SAMPLE_HTML,
            )
        )

    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns)
    monkeypatch.setattr(url_fetcher, "_default_transport_factory", _fake_transport)

    fetch_resp = client.post(
        f"/api/v1/integrations/{case_id}/documentation/url",
        headers=dev_headers,
        json={"url": "https://docs.shipping.example/webhooks.html#top"},
    )
    assert fetch_resp.status_code == 201
    assert fetch_resp.headers["X-Document-Deduplicated"] == "false"
    fetch_body = fetch_resp.json()
    assert fetch_body["source_type"] == "html"
    assert fetch_body["origin_kind"] == "url_fetch"
    assert fetch_body["origin_url"] == "https://docs.shipping.example/webhooks.html"

    # Duplicate fetch/upload with identical content deduplicates by SHA-256
    dup_html = client.post(
        f"/api/v1/integrations/{case_id}/documentation",
        headers=dev_headers,
        files={"file": ("dup.html", _SAMPLE_HTML, "text/html")},
    )
    assert dup_html.status_code == 201
    assert dup_html.headers["X-Document-Deduplicated"] == "true"
    assert dup_html.json()["id"] == fetch_body["id"]

    # 4. Trigger analyse-docs idempotently & run worker
    idem_headers = {**dev_headers, "Idempotency-Key": "m24-analyse-1"}
    j1 = client.post(f"/api/v1/integrations/{case_id}/analyse-docs", headers=idem_headers)
    assert j1.status_code == 202
    assert j1.headers["X-Idempotency-Replayed"] == "false"
    j2 = client.post(f"/api/v1/integrations/{case_id}/analyse-docs", headers=idem_headers)
    assert j2.status_code == 202
    assert j2.headers["X-Idempotency-Replayed"] == "true"

    worker = ExecutionWorker(
        settings=test_settings,
        session_factory=session_factory,
        worker_id="m24-worker-1",
    )
    summary = worker.run_once()
    assert summary["succeeded"] == 1

    # 5. Inspect FTS search, line/anchor pointers, and honest docs_ingested workflow state
    md_fts = client.get(
        f"/api/v1/integrations/{case_id}/documentation",
        params={"q": "Authorization"},
        headers=viewer_headers,
    ).json()
    assert md_fts["total_sections"] == 1
    assert md_fts["sections"][0]["source_pointer_json"]["line_start"] >= 5
    assert md_fts["sections"][0]["source_pointer_json"]["format"] == "markdown"

    html_fts = client.get(
        f"/api/v1/integrations/{case_id}/documentation",
        params={"q": "HMAC"},
        headers=viewer_headers,
    ).json()
    assert html_fts["total_sections"] == 1
    html_ptr = html_fts["sections"][0]["source_pointer_json"]
    assert html_ptr["anchor"] == "webhook-events"
    assert html_ptr["origin_url"] == "https://docs.shipping.example/webhooks.html"
    assert "alert(" not in html_fts["sections"][0]["content_text"]

    # Unified M2.5 enrichment promotes explicit MD POST /v1/shipments + HTML #webhook-events
    spec_resp = client.get(
        f"/api/v1/integrations/{case_id}/service-spec",
        headers=viewer_headers,
    )
    assert spec_resp.status_code == 200
    spec_json = spec_resp.json()["spec_json"]
    ep_keys = {(e["method"], e["path"]) for e in spec_json["endpoints"]}
    assert ("POST", "/v1/shipments") in ep_keys
    md_ev = next(
        ev
        for ep in spec_json["endpoints"]
        if ep["path"] == "/v1/shipments"
        for ev in ep["evidence"]
    )
    assert md_ev["format"] == "markdown"
    assert md_ev["line_start"] is not None
    assert any(
        ev["format"] == "html"
        and ev["anchor"] == "webhook-events"
        and ev["origin_url"] == "https://docs.shipping.example/webhooks.html"
        for ev in spec_json["documentation_references"]
    )
    case_resp = client.get(f"/api/v1/integrations/{case_id}", headers=viewer_headers)
    assert case_resp.json()["status"] == "spec_ready"

    # Verify audit trail completeness
    audit_resp = client.get(f"/api/v1/integrations/{case_id}/audit", headers=viewer_headers)
    ev_types = {ev["event_type"] for ev in audit_resp.json()["items"]}
    assert {
        "doc.uploaded",
        "doc.url_fetched",
        "doc.upload_deduplicated",
        "doc.parsed",
        "case.state_transitioned",
    }.issubset(ev_types)

    with session_factory() as session:
        rows = list(
            session.execute(
                select(DocumentationSource).where(
                    DocumentationSource.case_id == uuid.UUID(case_id)
                )
            ).scalars()
        )
        assert {r.parse_status for r in rows} == {"parsed"}
        audit_rows = list(
            session.execute(
                select(AuditEvent).where(AuditEvent.case_id == uuid.UUID(case_id))
            ).scalars()
        )
        assert len(audit_rows) >= 6
