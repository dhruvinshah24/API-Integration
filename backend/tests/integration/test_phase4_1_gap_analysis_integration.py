"""PostgreSQL + ExecutionWorker + API integration tests for Phase 4.1 GapMatrix."""

from __future__ import annotations

import io
import os
import stat
import uuid
import zipfile
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from alembic import command
from app.core.config import Settings, get_settings
from app.core.security import create_access_token, hash_password
from app.db.models import (
    AuditEvent,
    GapMatrixRecord,
    IntegrationCase,
    User,
    Workspace,
    WorkspaceMember,
)
from app.db.session import create_db_engine, create_session_factory, get_db
from app.main import create_app
from app.services.workflow.state_machine import WorkflowState
from app.worker.runner import ExecutionWorker

pytestmark = pytest.mark.integration

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_OPENAPI_V1 = b"""openapi: "3.0.3"
info:
  title: DemoPay API
  version: "1.0.0"
servers:
  - url: https://api.demopay.test/v1
components:
  securitySchemes:
    BearerAuth:
      type: http
      scheme: bearer
paths:
  /v1/orders:
    post:
      operationId: createOrder
      security:
        - BearerAuth: []
      requestBody:
        required: true
        content:
          application/json:
            schema:
              type: object
              required: [customer_id, amount_cents]
              properties:
                customer_id: { type: string }
                amount_cents: { type: integer }
      responses:
        "201":
          description: Created
"""

_OPENAPI_V2 = (
    _OPENAPI_V1
    + b"""
  /v1/refunds:
    post:
      operationId: createRefund
      responses:
        "201":
          description: Refund created
"""
)


def _alembic_config(migration_url: str) -> Config:
    cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    os.environ["ALEMBIC_DATABASE_URL"] = migration_url
    return cfg


def _make_php_zip(files: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    reg_attr = (stat.S_IFREG | 0o644) << 16
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel_path, content in files:
            info = zipfile.ZipInfo(rel_path)
            info.external_attr = reg_attr
            zf.writestr(info, content)
    return buf.getvalue()


@pytest.fixture()
def p41_world(tmp_path: Path) -> Any:
    base_settings = Settings(_env_file=None)
    migration_url = base_settings.test_migration_database_url
    app_url = base_settings.test_database_url
    assert "iap_test_db" in migration_url and "iap_test_db" in app_url

    cfg = _alembic_config(migration_url)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")

    truncate_sql = text(
        "TRUNCATE TABLE gap_matrices, capability_maps, repository_sources, "
        "service_specifications, documentation_sections, documentation_sources, "
        "audit_events, idempotency_keys, jobs, integration_cases, "
        "workspace_members, workspaces, users RESTART IDENTITY CASCADE"
    )
    with create_db_engine(migration_url).begin() as conn:
        conn.execute(truncate_sql)

    try:
        storage_dir = tmp_path / "storage"
        test_settings = Settings(
            _env_file=None,
            app_env="test",
            storage_root=storage_dir,
            database_url=app_url,
            migration_database_url=migration_url,
            test_database_url=app_url,
            test_migration_database_url=migration_url,
            repo_parse_timeout_seconds=45.0,
        )
        engine = create_db_engine(app_url)
        session_factory = create_session_factory(engine)
        pwd = hash_password("Phase4Test!123")

        with session_factory() as s:
            dev = User(
                email="p41-dev@test.local",
                hashed_password=pwd,
                full_name="P41 Dev",
            )
            viewer = User(
                email="p41-view@test.local",
                hashed_password=pwd,
                full_name="P41 View",
            )
            outsider = User(
                email="p41-out@test.local",
                hashed_password=pwd,
                full_name="P41 Out",
            )
            s.add_all([dev, viewer, outsider])
            s.flush()

            ws_alpha = Workspace(name="Alpha P41", slug="alpha-p41", owner_id=dev.id)
            ws_beta = Workspace(name="Beta P41", slug="beta-p41", owner_id=outsider.id)
            s.add_all([ws_alpha, ws_beta])
            s.flush()

            s.add_all(
                [
                    WorkspaceMember(workspace_id=ws_alpha.id, user_id=dev.id, role="developer"),
                    WorkspaceMember(workspace_id=ws_alpha.id, user_id=viewer.id, role="viewer"),
                    WorkspaceMember(workspace_id=ws_beta.id, user_id=outsider.id, role="admin"),
                ]
            )
            c_docs_first = IntegrationCase(
                workspace_id=ws_alpha.id,
                created_by=dev.id,
                title="Docs First Case",
                goal="Gap analysis docs-first",
            )
            c_repo_first = IntegrationCase(
                workspace_id=ws_alpha.id,
                created_by=dev.id,
                title="Repo First Case",
                goal="Gap analysis repo-first",
            )
            s.add_all([c_docs_first, c_repo_first])
            s.commit()
            dev_id, viewer_id, outsider_id = dev.id, viewer.id, outsider.id
            ws_alpha_id, ws_beta_id = ws_alpha.id, ws_beta.id
            case_docs_id, case_repo_id = c_docs_first.id, c_repo_first.id

        app = create_app(test_settings)

        def _override_db() -> Any:
            with session_factory() as s:
                yield s

        app.dependency_overrides[get_db] = _override_db
        app.dependency_overrides[get_settings] = lambda: test_settings
        client = TestClient(app)

        def _hdr(uid: uuid.UUID, email: str, ws: uuid.UUID) -> dict[str, str]:
            tok, _ = create_access_token(user_id=uid, email=email, settings=test_settings)
            return {"Authorization": f"Bearer {tok}", "X-Workspace-Id": str(ws)}

        yield {
            "client": client,
            "settings": test_settings,
            "session_factory": session_factory,
            "dev_headers": _hdr(dev_id, "p41-dev@test.local", ws_alpha_id),
            "viewer_headers": _hdr(viewer_id, "p41-view@test.local", ws_alpha_id),
            "outsider_headers": _hdr(outsider_id, "p41-out@test.local", ws_beta_id),
            "case_docs_id": str(case_docs_id),
            "case_repo_id": str(case_repo_id),
        }
        engine.dispose()
    finally:
        os.environ.pop("ALEMBIC_DATABASE_URL", None)
        with create_db_engine(migration_url).begin() as conn:
            conn.execute(truncate_sql)


def test_gap_analysis_lifecycle_preconditions_idempotency_staleness_and_isolation(
    p41_world: dict[str, Any],
) -> None:
    client: TestClient = p41_world["client"]
    settings: Settings = p41_world["settings"]
    session_factory = p41_world["session_factory"]
    dev_h: dict[str, str] = p41_world["dev_headers"]
    viewer_h: dict[str, str] = p41_world["viewer_headers"]
    outsider_h: dict[str, str] = p41_world["outsider_headers"]
    case_docs = p41_world["case_docs_id"]
    case_repo = p41_world["case_repo_id"]

    php_zip = _make_php_zip(
        [
            (
                "composer.json",
                b'{"name": "acme/demo", "require": {"php": "^8.2", "laravel/framework": "^11.0"}}',
            ),
            (
                "routes/api.php",
                b"<?php\nuse Illuminate\\Support\\Facades\\Route;\n"
                b"use App\\Http\\Controllers\\OrderController;\n"
                b"Route::middleware('auth:sanctum')->post('/v1/orders', "
                b"[OrderController::class, 'store']);\n",
            ),
            (
                "app/Http/Controllers/OrderController.php",
                b"<?php\nnamespace App\\Http\\Controllers;\n"
                b"use Illuminate\\Http\\Request;\n"
                b"class OrderController {\n"
                b"  public function store(Request $request) {\n"
                b"    $request->validate(['customer_id' => 'required', "
                b"'amount_cents' => 'required']);\n"
                b"    return response()->json(['ok' => true], 201);\n"
                b"  }\n"
                b"}\n",
            ),
        ]
    )

    worker = ExecutionWorker(settings=settings, session_factory=session_factory, worker_id="p41-w")

    # 1. Preconditions & RBAC: missing inputs rejected (422), viewer 403, outsider 404
    assert (
        client.post(
            f"/api/v1/integrations/{case_docs}/gap-analysis",
            headers={**viewer_h, "Idempotency-Key": "gap-v1"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_docs}/gap-analysis",
            headers={**outsider_h, "Idempotency-Key": "gap-out"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_docs}/gap-analysis",
            headers={**dev_h, "Idempotency-Key": "gap-pre-0"},
        ).status_code
        == 422
    )

    # 2. Docs-first pipeline on case_docs: gate stays closed after docs-only!
    assert (
        client.post(
            f"/api/v1/integrations/{case_docs}/documentation",
            headers=dev_h,
            files={"file": ("demopay.yaml", _OPENAPI_V1, "application/yaml")},
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_docs}/analyse-docs",
            headers={**dev_h, "Idempotency-Key": "docs-1"},
        ).status_code
        == 202
    )
    assert worker.run_once()["succeeded"] == 1
    assert (
        client.post(
            f"/api/v1/integrations/{case_docs}/gap-analysis",
            headers={**dev_h, "Idempotency-Key": "gap-pre-1"},
        ).status_code
        == 422
    )

    # Complete repo side on case_docs
    assert (
        client.post(
            f"/api/v1/integrations/{case_docs}/repository",
            headers=dev_h,
            files={"file": ("app.zip", php_zip, "application/zip")},
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_docs}/analyse-repo",
            headers={**dev_h, "Idempotency-Key": "repo-1"},
        ).status_code
        == 202
    )
    assert worker.run_once()["succeeded"] == 1
    assert (
        client.get(f"/api/v1/integrations/{case_docs}", headers=viewer_h).json()["status"]
        == WorkflowState.REPO_ANALYSED.value
    )

    # 3. Repo-first pipeline on case_repo: gate stays closed after repo-only!
    assert (
        client.post(
            f"/api/v1/integrations/{case_repo}/repository",
            headers=dev_h,
            files={"file": ("app.zip", php_zip, "application/zip")},
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_repo}/analyse-repo",
            headers={**dev_h, "Idempotency-Key": "repo-first-1"},
        ).status_code
        == 202
    )
    assert worker.run_once()["succeeded"] == 1
    assert (
        client.post(
            f"/api/v1/integrations/{case_repo}/gap-analysis",
            headers={**dev_h, "Idempotency-Key": "gap-repo-only"},
        ).status_code
        == 422
    )

    assert (
        client.post(
            f"/api/v1/integrations/{case_repo}/documentation",
            headers=dev_h,
            files={"file": ("demopay.yaml", _OPENAPI_V1, "application/yaml")},
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_repo}/analyse-docs",
            headers={**dev_h, "Idempotency-Key": "docs-after-repo-1"},
        ).status_code
        == 202
    )
    assert worker.run_once()["succeeded"] == 1
    assert (
        client.get(f"/api/v1/integrations/{case_repo}", headers=viewer_h).json()["status"]
        == WorkflowState.REPO_ANALYSED.value
    )

    # 4. Run gap analysis on case_docs + verify idempotency replay & identical-input reuse
    g1 = client.post(
        f"/api/v1/integrations/{case_docs}/gap-analysis",
        headers={**dev_h, "Idempotency-Key": "gap-run-1"},
    )
    assert g1.status_code == 202 and g1.headers["X-Idempotency-Replayed"] == "false"
    g1_replay = client.post(
        f"/api/v1/integrations/{case_docs}/gap-analysis",
        headers={**dev_h, "Idempotency-Key": "gap-run-1"},
    )
    assert g1_replay.status_code == 202 and g1_replay.headers["X-Idempotency-Replayed"] == "true"
    assert g1_replay.json()["id"] == g1.json()["id"]

    assert worker.run_once()["succeeded"] == 1

    gaps_resp = client.get(f"/api/v1/integrations/{case_docs}/gaps", headers=viewer_h)
    assert gaps_resp.status_code == 200
    body = gaps_resp.json()
    assert body["version"] == 1
    assert body["analysis_status"] == "valid"
    assert body["is_current"] is True
    assert body["primary_framework"] == "laravel"
    assert body["total_items"] >= 4
    assert (
        client.get(f"/api/v1/integrations/{case_docs}/gaps", headers=outsider_h).status_code == 404
    )
    assert (
        client.get(f"/api/v1/integrations/{case_docs}", headers=viewer_h).json()["status"]
        == WorkflowState.GAPS_IDENTIFIED.value
    )

    # Pagination + status filter work cleanly
    paged_resp = client.get(
        f"/api/v1/integrations/{case_docs}/gaps?limit=1&offset=0&status=already_implemented",
        headers=viewer_h,
    )
    assert paged_resp.status_code == 200
    assert len(paged_resp.json()["matrix_json"]["items"]) <= 1

    # Re-running with IDENTICAL inputs reuses v1 rather than creating duplicate v2
    assert (
        client.post(
            f"/api/v1/integrations/{case_docs}/gap-analysis",
            headers={**dev_h, "Idempotency-Key": "gap-run-reuse"},
        ).status_code
        == 202
    )
    assert worker.run_once()["succeeded"] == 1
    assert (
        client.get(f"/api/v1/integrations/{case_docs}/gaps", headers=viewer_h).json()["version"]
        == 1
    )

    # 5. Changed source invalidates GapMatrix (marks v1 stale, prevents GET /gaps serving stale)
    assert (
        client.post(
            f"/api/v1/integrations/{case_docs}/documentation",
            headers=dev_h,
            files={"file": ("demopay_v2.yaml", _OPENAPI_V2, "application/yaml")},
        ).status_code
        == 201
    )
    # Before re-analysing docs, v1 is stale -> GET /gaps returns 404, POST /gap-analysis 422
    assert client.get(f"/api/v1/integrations/{case_docs}/gaps", headers=viewer_h).status_code == 404
    assert (
        client.post(
            f"/api/v1/integrations/{case_docs}/gap-analysis",
            headers={**dev_h, "Idempotency-Key": "gap-before-reanalyse"},
        ).status_code
        == 422
    )
    # Historical ?version=1 still inspectable and clearly labeled stale!
    v1_hist = client.get(f"/api/v1/integrations/{case_docs}/gaps?version=1", headers=viewer_h)
    assert v1_hist.status_code == 200 and v1_hist.json()["analysis_status"] == "stale"

    # Re-analyse docs -> case returns to REPO_ANALYSED, then re-run gap analysis -> creates v2
    assert (
        client.post(
            f"/api/v1/integrations/{case_docs}/analyse-docs",
            headers={**dev_h, "Idempotency-Key": "docs-2"},
        ).status_code
        == 202
    )
    assert worker.run_once()["succeeded"] == 1
    assert (
        client.get(f"/api/v1/integrations/{case_docs}", headers=viewer_h).json()["status"]
        == WorkflowState.REPO_ANALYSED.value
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_docs}/gap-analysis",
            headers={**dev_h, "Idempotency-Key": "gap-run-2"},
        ).status_code
        == 202
    )
    assert worker.run_once()["succeeded"] == 1

    v2_resp = client.get(f"/api/v1/integrations/{case_docs}/gaps", headers=viewer_h)
    assert v2_resp.status_code == 200
    assert v2_resp.json()["version"] == 2
    assert v2_resp.json()["analysis_status"] == "valid"
    assert v2_resp.json()["is_current"] is True

    # Audit events & DB integrity verified
    with session_factory() as s:
        cid = uuid.UUID(case_docs)
        mats = list(
            s.execute(
                select(GapMatrixRecord)
                .where(GapMatrixRecord.case_id == cid)
                .order_by(GapMatrixRecord.version)
            ).scalars()
        )
        assert [(m.version, m.analysis_status, m.is_current) for m in mats] == [
            (1, "stale", False),
            (2, "valid", True),
        ]
        ev_types = {
            e.event_type
            for e in s.execute(select(AuditEvent).where(AuditEvent.case_id == cid)).scalars()
        }
        assert {"gap_analysis.completed", "gap_analysis.reused", "gap_matrix.invalidated"}.issubset(
            ev_types
        )

    # 6. Concurrent source upload mid-analysis blocks persisting an outdated GapMatrix
    import threading

    from app.services.planning.gap_matcher import GapMatcher
    from app.worker.registry import JobExecutionContext, PermanentJobError

    orig_build = GapMatcher.build_gap_matrix

    def _race_during_match(self: GapMatcher, **kwargs: Any) -> Any:
        # Simulate another request uploading a new OpenAPI file while matching runs
        up = client.post(
            f"/api/v1/integrations/{case_repo}/documentation",
            headers=dev_h,
            files={"file": ("race_doc.yaml", _OPENAPI_V2, "application/yaml")},
        )
        assert up.status_code == 201
        return orig_build(self, **kwargs)

    from app.worker.handlers.analyse_gaps import AnalyseGapsHandler

    gap_job = client.post(
        f"/api/v1/integrations/{case_repo}/gap-analysis",
        headers={**dev_h, "Idempotency-Key": "gap-race-job"},
    )
    assert gap_job.status_code == 202
    race_handler = AnalyseGapsHandler(settings=settings, session_factory=session_factory)
    stop_ev = threading.Event()
    lease_ev = threading.Event()
    race_ctx = JobExecutionContext(
        job_id=uuid.UUID(gap_job.json()["id"]),
        case_id=uuid.UUID(case_repo),
        worker_id="race-worker",
        attempt=1,
        max_attempts=3,
        progress_callback=lambda _pct, _step: True,
        stop_event=stop_ev,
        lease_lost_event=lease_ev,
    )
    GapMatcher.build_gap_matrix = _race_during_match  # type: ignore[method-assign]
    try:
        with pytest.raises(PermanentJobError, match="Documentation sources have changed"):
            race_handler.execute({}, race_ctx)
    finally:
        GapMatcher.build_gap_matrix = orig_build  # type: ignore[method-assign]

    assert client.get(f"/api/v1/integrations/{case_repo}/gaps", headers=viewer_h).status_code == 404


def test_original_payments_demo_through_worker_and_api(p41_world: dict[str, Any]) -> None:
    fixtures = Path(__file__).resolve().parents[1] / "fixtures" / "payments"
    client: TestClient = p41_world["client"]
    prefix = f"/api/v1/integrations/{p41_world['case_docs_id']}"
    headers: dict[str, str] = p41_world["dev_headers"]
    worker = ExecutionWorker(
        settings=p41_world["settings"],
        session_factory=p41_world["session_factory"],
        worker_id="payments-regression",
    )

    for resource, filename, content_type in (
        ("documentation", "payments-api.yaml", "application/yaml"),
        ("repository", "sample-php-app.zip", "application/zip"),
    ):
        response = client.post(
            f"{prefix}/{resource}",
            headers={**headers, "Idempotency-Key": resource},
            files={"file": (filename, (fixtures / filename).read_bytes(), content_type)},
        )
        assert response.status_code == 201, response.text
        if resource == "repository":
            assert len(response.json()["files_manifest_json"]) == 3

    for action in ("analyse-docs", "analyse-repo", "gap-analysis"):
        response = client.post(f"{prefix}/{action}", headers={**headers, "Idempotency-Key": action})
        assert response.status_code == 202, response.text
        assert worker.run_once()["succeeded"] == 1, action

    response = client.get(f"{prefix}/capability-map", headers=headers)
    assert response.status_code == 200, response.text
    capability = response.json()["map_json"]
    assert capability["framework_detection"]["primary_framework"] == "generic_php"
    assert capability["coverage"]["analyzed_php_files"] == 3
    assert capability["coverage"]["syntax_error_files"] == []
    (outbound,) = capability["external_http_clients"]
    assert outbound["http_method"] == "POST"
    assert outbound["bearer_token"]
    assert outbound["target_url_or_expr"] == "{dyn}/payments"
    assert outbound["payload_fields"] == ["amount", "currency"]
    assert outbound["payload_evidence"][0]["file_path"].endswith("PaymentController.php")
    assert outbound["json_response_evidence"][0]["line_start"] == 13
    assert any(ref["config_key"] == "services.acme.url" for ref in capability["config_references"])

    response = client.get(f"{prefix}/gaps", headers=headers)
    assert response.status_code == 200, response.text
    result = response.json()
    by_key = {i["service_spec_fact"]["fact_key"]: i for i in result["matrix_json"]["items"]}
    assert by_key["POST /payments"]["status"] == "partially_implemented"
    assert by_key["POST /payments auth"]["status"] == "already_implemented"
    payload = by_key["POST /payments request"]
    # The outbound mapping supplies both fields, but has no request-local validation.
    assert payload["status"] == "partially_implemented"
    assert "validation was not verified" in payload["explanation"]
    assert payload["service_spec_fact"]["details_json"]["all_fields"] == ["amount", "currency"]
    # v1.11+ separates PaymentClient::create() decoding JSON from a status
    # check. PaymentController::create() re-encodes the body without the upstream status.
    responses = by_key["POST /payments responses"]
    assert result["matrix_json"]["rules_version"] == "gap-rules-1.26"
    assert responses["status"] == "requires_investigation"
    assert responses["matching_rule_id"] == "RULE-RESP-CALLER-UNVERIFIED"
    assert "HTTP fakes" in responses["recommended_next_action"]
    header = by_key["POST /payments Idempotency-Key"]
    assert header["status"] == "missing" and header["category"] == "http_header"
    assert header["doc_evidence"][0]["schema_path"] == "paths./payments.post.parameters[0]"
    for key in ("GET /payments", "GET /payments/{payment_id}"):
        assert by_key[key]["status"] == "missing"
        assert by_key[key]["code_evidence"] == []
    base = by_key["https://api.acme.test/v1"]
    assert base["status"] == "partially_implemented"
    assert any(ref["symbol_or_path"] == "services.acme.url" for ref in base["matched_capabilities"])
    assert all(
        ref["capability_section"] != "routes"
        for row in by_key.values()
        for ref in row["matched_capabilities"]
    )
    print(
        "Persisted Payments CapabilityMap",
        result["capability_map_version"],
        outbound["target_url_or_expr"],
        outbound["payload_fields"],
    )
    print("Persisted Payments GapMatrix", result["version"], result["summary"])
    print({key: row["status"] for key, row in by_key.items()})


def test_corrected_northstar_demo_through_worker_and_api(p41_world: dict[str, Any]) -> None:
    fixtures = Path(__file__).resolve().parents[1] / "fixtures" / "northstar"
    client: TestClient = p41_world["client"]
    prefix = f"/api/v1/integrations/{p41_world['case_docs_id']}"
    headers = p41_world["dev_headers"]
    worker = ExecutionWorker(
        settings=p41_world["settings"],
        session_factory=p41_world["session_factory"],
        worker_id="northstar-regression",
    )

    for resource, filename, media_type in (
        ("documentation", "northstar-inventory-api.yaml", "application/yaml"),
        ("repository", "northstar-inventory-php-app.zip", "application/zip"),
    ):
        response = client.post(
            f"{prefix}/{resource}",
            headers={**headers, "Idempotency-Key": resource},
            files={"file": (filename, (fixtures / filename).read_bytes(), media_type)},
        )
        assert response.status_code == 201, response.text

    for action in ("analyse-docs", "analyse-repo", "gap-analysis"):
        response = client.post(f"{prefix}/{action}", headers={**headers, "Idempotency-Key": action})
        assert response.status_code == 202, response.text
        assert worker.run_once()["succeeded"] == 1, action

    response = client.get(f"{prefix}/capability-map", headers=headers)
    assert response.status_code == 200, response.text
    capability = response.json()["map_json"]
    framework = capability["framework_detection"]
    assert framework["primary_framework"] == "laravel"
    assert framework["php_version_constraint"] == "^8.2"
    assert framework["php_version_resolution_status"] == "range_resolved"
    assert framework["parser_target_php_version"] == "8.4"
    (laravel,) = framework["detected_frameworks"]
    assert laravel["version_constraint"] == "^11.0"
    assert laravel["evidence"][0]["file_path"].endswith("/composer.json")

    response = client.get(f"{prefix}/gaps", headers=headers)
    assert response.status_code == 200, response.text
    gap = response.json()
    rows = {item["service_spec_fact"]["fact_key"]: item for item in gap["matrix_json"]["items"]}
    assert not any(item["category"] == "error_handling" for item in rows.values())
    post = rows["POST /items"]
    assert post["matching_rule_id"] == "RULE-EP-EXTEND-HEADERS"
    assert "unspecified for HTTP 400, 401" in rows["POST /items responses"]["explanation"]
    assert "unspecified for HTTP 404" in rows["GET /items/{item_id} responses"]["explanation"]
    requirement_ids = {post["requirement_id"]}
    for header in ("Idempotency-Key", "X-Warehouse-ID"):
        row = rows[f"POST /items {header}"]
        assert row["category"] == "http_header" and row["status"] == "missing"
        requirement_ids.add(row["requirement_id"])
    base = rows["https://api.northstar-inventory.test/v1"]
    assert base["status"] == "partially_implemented"
    assert "NORTHSTAR_API_URL can override this default" in base["explanation"]
    assert any(e["file_path"].endswith("/config/services.php") for e in base["code_evidence"])
    assert all(
        e["symbol_name"] == "services.northstar.url"
        for e in base["code_evidence"]
        if e["file_path"].endswith("/config/services.php")
    )

    response = client.post(f"{prefix}/plans", headers={**headers, "Idempotency-Key": "plans"})
    assert response.status_code == 202, response.text
    job_id = response.json()["id"]
    assert worker.run_once()["succeeded"] == 0
    job = client.get(f"/api/v1/jobs/{job_id}", headers=headers)
    assert job.status_code == 200, job.text
    assert job.json()["status"] == "failed"
    assert "requires human investigation" in str(job.json()["error_json"])
    assert client.get(f"{prefix}/plans/current", headers=headers).status_code == 404
    with p41_world["session_factory"]() as session:
        audit = session.scalars(
            select(AuditEvent).where(
                AuditEvent.resource_id == job_id,
                AuditEvent.event_type == "ai.review.call_recorded",
            )
        ).all()
    (compiled,) = [
        event.details_json["compiled_plan"] for event in audit
        if "compiled_plan" in event.details_json
    ]
    assert compiled["api_integration_steps"] == []
    review = compiled["plan_review"]
    dispositions = {row["requirement_id"]: row for row in review["dispositions"]}
    for rid in requirement_ids:
        assert dispositions[rid]["kind"] == "investigation"
        (call,) = review["operation_evidence"][rid]["calls"]
        assert call["mapping"] == "unresolved"
        assert call["target"] == "{dyn}/items"
