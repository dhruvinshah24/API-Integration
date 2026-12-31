"""PostgreSQL + ExecutionWorker integration tests for Milestone 2.5 unified enrichment."""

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
from PIL import Image, ImageDraw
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

_OPENAPI_YAML = b"""
openapi: 3.0.3
info:
  title: Commerce Gateway API
  version: "3.1.0"
servers:
  - url: https://api.commerce-unified.local/v3
security:
  - BearerAuth: []
components:
  securitySchemes:
    BearerAuth:
      type: http
      scheme: bearer
  schemas:
    OrderInput:
      type: object
      required: [total_cents]
      properties:
        total_cents:
          type: integer
paths:
  /orders:
    post:
      operationId: createOrder
      summary: Create order from OpenAPI schema
      requestBody:
        required: true
        content:
          application/json:
            schema:
              $ref: "#/components/schemas/OrderInput"
      responses:
        "201":
          description: Created
"""

_MARKDOWN_GUIDE = b"""# Operations & Rate Limits

Required Header: Idempotency-Key
Global quota allows 120 requests per minute with Retry-After headers.

## Additional Endpoints

### GET /orders/{orderId}

Retrieve an order by ID.
"""

_HTML_AUTH_WEBHOOKS = b"""<!DOCTYPE html>
<html>
  <head><script>alert(1);</script></head>
  <body>
    <section id="legacy-auth">
      <h2>Legacy Basic Auth & Signature</h2>
      <p>Legacy integrations use Basic auth.</p>
      <p>Webhook notifications require HMAC-SHA256 webhook signature verification.</p>
    </section>
  </body>
</html>
"""


def _build_pdf_with_text(lines: list[str]) -> bytes:
    """Build a valid multi-line single-page PDF using PIL for quick deterministic text."""
    # Use raw minimal PDF content stream (Helvetica Type1) so pdfplumber extracts exact text cleanly
    body_ops = ["BT /F1 18 Tf 50 750 Td (PDF Manual) Tj ET"]
    for idx, line in enumerate(lines):
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        body_ops.append(f"BT /F1 11 Tf 50 {710 - idx * 18} Td ({escaped}) Tj ET")
    stream_bytes = "\n".join(body_ops).encode("latin-1")

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count 1 /Kids [ 5 0 R ] >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream_bytes)).encode("ascii") + b" >>\nstream\n"
        + stream_bytes
        + b"\nendstream",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 3 0 R >> >> /Contents 4 0 R >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj_num, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{obj_num} 0 obj\n".encode("ascii"))
        out.extend(obj)
        out.extend(b"\nendobj\n")
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n"
        .encode("ascii")
    )
    # Keep Image/ImageDraw import cleanly referenced for helper parity
    _ = (Image, ImageDraw)
    return bytes(out)


@pytest.fixture(scope="module")
def migrated_m25_db_url() -> Generator[str, None, None]:
    """Ensure isolated iap_test_db is upgraded to latest revision."""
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
def m25_engines(migrated_m25_db_url: str) -> Generator[tuple[Engine, Engine], None, None]:
    """Provide runtime engine and cleanup on isolated iap_test_db."""
    app_engine = create_db_engine(migrated_m25_db_url, pool_size=8, max_overflow=8)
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
def m25_world(
    m25_engines: tuple[Engine, Engine],
    tmp_path: Path,
) -> dict[str, object]:
    """Seed developer, viewer, outsider users, two workspaces, and cases."""
    app_engine, _ = m25_engines
    session_factory: sessionmaker[Session] = create_session_factory(app_engine)
    storage_dir = tmp_path / "m25_storage"
    test_settings = Settings(
        _env_file=None,
        app_env="test",
        storage_root=storage_dir,
        max_doc_upload_bytes=65_536,
        max_pdf_upload_bytes=131_072,
        url_fetch_max_bytes=65_536,
    )

    with session_factory() as session:
        dev = User(
            email="m25-dev@test.local",
            hashed_password=hash_password("Pass!123"),
            full_name="M25 Dev",
        )
        viewer = User(
            email="m25-viewer@test.local",
            hashed_password=hash_password("Pass!123"),
            full_name="M25 Viewer",
        )
        outsider = User(
            email="m25-outsider@test.local",
            hashed_password=hash_password("Pass!123"),
            full_name="M25 Outsider",
        )
        session.add_all([dev, viewer, outsider])
        session.flush()

        ws_alpha = Workspace(name="M25 Alpha", slug="m25-alpha", owner_id=dev.id)
        ws_beta = Workspace(name="M25 Beta", slug="m25-beta", owner_id=outsider.id)
        session.add_all([ws_alpha, ws_beta])
        session.flush()

        session.add_all(
            [
                WorkspaceMember(workspace_id=ws_alpha.id, user_id=dev.id, role="developer"),
                WorkspaceMember(workspace_id=ws_alpha.id, user_id=viewer.id, role="viewer"),
                WorkspaceMember(workspace_id=ws_beta.id, user_id=outsider.id, role="admin"),
            ]
        )
        case_multi = IntegrationCase(
            workspace_id=ws_alpha.id,
            created_by=dev.id,
            title="Unified Commerce Case",
            goal="Merge OpenAPI, Postman, MD, PDF, and HTTPS HTML cleanly.",
        )
        case_pdf_only = IntegrationCase(
            workspace_id=ws_alpha.id,
            created_by=dev.id,
            title="PDF Only Honest Case",
            goal="Verify PDF-only does not invent a fake ServiceSpec.",
        )
        case_auth_html = IntegrationCase(
            workspace_id=ws_alpha.id,
            created_by=dev.id,
            title="Auth Only HTML Case",
            goal="Verify auth-only HTML does not invent endpoints.",
        )
        session.add_all([case_multi, case_pdf_only, case_auth_html])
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
            "case_multi_id": str(case_multi.id),
            "case_pdf_id": str(case_pdf_only.id),
            "case_auth_id": str(case_auth_html.id),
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


def test_unified_multisource_worker_conflicts_and_reanalysis_determinism(
    m25_world: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = m25_world["client"]
    assert isinstance(client, TestClient)
    case_id = str(m25_world["case_multi_id"])
    session_factory = m25_world["session_factory"]
    assert isinstance(session_factory, sessionmaker)
    test_settings = m25_world["settings"]
    assert isinstance(test_settings, Settings)
    dev_headers = m25_world["dev_headers"]
    assert isinstance(dev_headers, dict)
    viewer_headers = m25_world["viewer_headers"]
    assert isinstance(viewer_headers, dict)
    outsider_headers = m25_world["outsider_headers"]
    assert isinstance(outsider_headers, dict)

    # RBAC & workspace isolation check
    outsider_spec = client.get(
        f"/api/v1/integrations/{case_id}/service-spec",
        headers=outsider_headers,
    )
    assert outsider_spec.status_code == 404

    # 1. Upload OpenAPI, Markdown, and conflicting PDF rate-limit
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/documentation",
            headers=dev_headers,
            files={"file": ("api.yaml", _OPENAPI_YAML, "application/yaml")},
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/documentation",
            headers=dev_headers,
            files={"file": ("ops.md", _MARKDOWN_GUIDE, "text/markdown")},
        ).status_code
        == 201
    )
    pdf_bytes = _build_pdf_with_text(
        [
            "Rate Limit: 60 requests per minute during peak windows.",
            "POST /orders accepts JSON payload and creates order.",
        ]
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/documentation",
            headers=dev_headers,
            files={"file": ("guide.pdf", pdf_bytes, "application/pdf")},
        ).status_code
        == 201
    )

    # 2. Fetch HTML auth + webhook notes via mocked safe HTTPS URL fetcher
    def _fake_dns(_h: str, _p: int, **_kw: Any) -> list[tuple[Any, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 443))]

    def _fake_transport(_pins: dict[str, str], _ct: float, _rt: float) -> httpx.BaseTransport:
        return httpx.MockTransport(
            lambda _req: httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                content=_HTML_AUTH_WEBHOOKS,
            )
        )

    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns)
    monkeypatch.setattr(url_fetcher, "_default_transport_factory", _fake_transport)

    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/documentation/url",
            headers=dev_headers,
            json={"url": "https://docs.commerce.example/auth.html"},
        ).status_code
        == 201
    )

    # 3. Enqueue & execute unified analyse-docs job idempotently
    j_headers = {**dev_headers, "Idempotency-Key": "m25-run-1"}
    r1 = client.post(f"/api/v1/integrations/{case_id}/analyse-docs", headers=j_headers)
    assert r1.status_code == 202
    assert r1.headers["X-Idempotency-Replayed"] == "false"

    worker = ExecutionWorker(
        settings=test_settings,
        session_factory=session_factory,
        worker_id="m25-worker-1",
    )
    assert worker.run_once()["succeeded"] == 1

    spec_v1 = client.get(
        f"/api/v1/integrations/{case_id}/service-spec",
        headers=viewer_headers,
    )
    assert spec_v1.status_code == 200
    body1 = spec_v1.json()
    assert body1["version"] == 1
    spec1 = body1["spec_json"]

    # Endpoints merged cleanly without duplicating POST /orders
    ep_pairs = [(e["method"], e["path"]) for e in spec1["endpoints"]]
    assert ep_pairs.count(("POST", "/orders")) == 1
    assert ("GET", "/orders/{orderId}") in ep_pairs
    orders_ep = next(e for e in spec1["endpoints"] if e["path"] == "/orders")
    assert {ev["format"] for ev in orders_ep["evidence"]} == {"openapi_yaml", "pdf"}
    assert len(spec1["rate_limits"]) == 2
    assert any(h["name"] == "Idempotency-Key" for h in spec1["required_headers"])
    assert any(c["category"] == "webhook_signature" for c in spec1["constraints"])
    conflict_fields = {c["field_path"] for c in spec1["conflicts"]}
    assert {"rate_limits", "auth_schemes"}.issubset(conflict_fields)

    # 4. Trigger deterministic re-analysis (v2 matches v1 deterministically)
    r2 = client.post(
        f"/api/v1/integrations/{case_id}/analyse-docs",
        headers={**dev_headers, "Idempotency-Key": "m25-run-2"},
    )
    assert r2.status_code == 202
    assert worker.run_once()["succeeded"] == 1

    spec_v2 = client.get(
        f"/api/v1/integrations/{case_id}/service-spec",
        headers=viewer_headers,
    ).json()
    assert spec_v2["version"] == 2
    assert spec_v2["spec_json"] == spec1

    # Audit events check
    with session_factory() as session:
        cid = uuid.UUID(case_id)
        sources = list(
            session.execute(
                select(DocumentationSource).where(DocumentationSource.case_id == cid)
            ).scalars()
        )
        assert len(sources) == 4
        assert {s.parse_status for s in sources} == {"parsed"}
        audit_types = {
            ev.event_type
            for ev in session.execute(
                select(AuditEvent).where(AuditEvent.case_id == cid)
            ).scalars()
        }
        assert {"doc.uploaded", "doc.url_fetched", "doc.parsed", "spec.generated"}.issubset(
            audit_types
        )


def test_pdf_only_and_auth_only_html_respect_incomplete_doc_rules(
    m25_world: dict[str, object],
) -> None:
    client = m25_world["client"]
    assert isinstance(client, TestClient)
    case_pdf = str(m25_world["case_pdf_id"])
    case_auth = str(m25_world["case_auth_id"])
    session_factory = m25_world["session_factory"]
    assert isinstance(session_factory, sessionmaker)
    test_settings = m25_world["settings"]
    assert isinstance(test_settings, Settings)
    dev_headers = m25_world["dev_headers"]
    assert isinstance(dev_headers, dict)
    viewer_headers = m25_world["viewer_headers"]
    assert isinstance(viewer_headers, dict)

    pdf_bytes = _build_pdf_with_text(
        ["Rate Limit: 50 requests per minute.", "POST /v1/charges creates charge."]
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_pdf}/documentation",
            headers=dev_headers,
            files={"file": ("only.pdf", pdf_bytes, "application/pdf")},
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_pdf}/analyse-docs",
            headers={**dev_headers, "Idempotency-Key": "m25-pdf-only"},
        ).status_code
        == 202
    )

    auth_html = (
        b"<html><body><section id='auth'><h1>Auth Guide</h1>"
        b"<p>Bearer token required in Authorization: Bearer header.</p>"
        b"</section></body></html>"
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_auth}/documentation",
            headers=dev_headers,
            files={"file": ("auth-only.html", auth_html, "text/html")},
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_auth}/analyse-docs",
            headers={**dev_headers, "Idempotency-Key": "m25-auth-only"},
        ).status_code
        == 202
    )

    worker = ExecutionWorker(
        settings=test_settings,
        session_factory=session_factory,
        worker_id="m25-worker-2",
    )
    assert worker.run_once()["succeeded"] == 2

    # PDF-only case must NOT produce a fabricated standalone ServiceSpec
    pdf_only_spec = client.get(
        f"/api/v1/integrations/{case_pdf}/service-spec",
        headers=viewer_headers,
    )
    assert pdf_only_spec.status_code == 404
    assert (
        client.get(f"/api/v1/integrations/{case_pdf}", headers=viewer_headers).json()["status"]
        == "docs_ingested"
    )

    # Auth-only HTML enriches auth_schemes without inventing endpoints
    auth_spec_resp = client.get(
        f"/api/v1/integrations/{case_auth}/service-spec",
        headers=viewer_headers,
    )
    assert auth_spec_resp.status_code == 200
    auth_spec = auth_spec_resp.json()["spec_json"]
    assert auth_spec["endpoints"] == []
    assert "endpoints" in auth_spec["unknown_fields"]
    assert any(a["name"] == "BearerAuth" for a in auth_spec["auth_schemes"])
