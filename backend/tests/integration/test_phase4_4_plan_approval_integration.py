"""PostgreSQL + API + Concurrency integration tests for Phase 4.4 Plan Approval Ledger."""

from __future__ import annotations

import io
import os
import stat
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config
from docx import Document
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import DBAPIError, ProgrammingError

from alembic import command
from app.core.config import Settings, get_settings
from app.core.security import create_access_token, hash_password
from app.db.models import (
    AuditEvent,
    GapMatrixRecord,
    Job,
    PlanApproval,
    User,
    Workspace,
    WorkspaceMember,
)
from app.db.session import create_db_engine, create_session_factory, get_db
from app.main import create_app
from app.worker.runner import ExecutionWorker

pytestmark = pytest.mark.integration

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_OPENAPI_V1 = b"""openapi: "3.0.3"
info:
  title: DemoPay API
  version: "1.0.0"
servers:
  - url: https://api.demopay.test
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
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        reg_attr = (stat.S_IFREG | 0o644) << 16
        for rel_path, content in files:
            info = zipfile.ZipInfo(rel_path)
            info.external_attr = reg_attr
            zf.writestr(info, content)
    return buf.getvalue()


def _sample_php_zip() -> bytes:
    return _make_php_zip(
        [
            (
                "composer.json",
                b'{"name": "acme/demo", "require": {"php": "^8.3", "laravel/framework": "^13.17"}}',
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
                b"    $request->validate(['customer_id' => 'required']);\n"
                # Lifecycle tests need an outbound call the compiler can scope.
                b"    \\Illuminate\\Support\\Facades\\Http::post("
                b"'https://api.demopay.test/v1/orders', "
                b"['customer_id' => $request->input('customer_id')]);\n"
                b"    return response()->json(['ok' => true], 201);\n"
                b"  }\n"
                b"}\n",
            ),
        ]
    )


def _sample_php_zip_v2() -> bytes:
    return _make_php_zip(
        [
            (
                "composer.json",
                b'{"name": "acme/demo", "require": {"php": "^8.3", "laravel/framework": "^13.17"}}',
            ),
            (
                "routes/api.php",
                b"<?php\nuse Illuminate\\Support\\Facades\\Route;\n"
                b"use App\\Http\\Controllers\\OrderController;\n"
                b"Route::middleware('auth:sanctum')->post('/v1/orders', "
                b"[OrderController::class, 'store']);\n"
                b"Route::post('/v1/refunds', [OrderController::class, 'refund']);\n",
            ),
            (
                "app/Http/Controllers/OrderController.php",
                b"<?php\nnamespace App\\Http\\Controllers;\n"
                b"use Illuminate\\Http\\Request;\n"
                b"class OrderController {\n"
                b"  public function store(Request $request) {\n"
                b"    \\Illuminate\\Support\\Facades\\Http::post("
                b"'https://api.demopay.test/v1/orders', "
                b"['customer_id' => $request->input('customer_id')]);\n"
                b"    return response()->json(['ok' => true], 201);\n"
                b"  }\n"
                b"  public function refund(Request $request) {\n"
                b"    return response()->json(['refunded' => true], 201);\n"
                b"  }\n"
                b"}\n",
            ),
        ]
    )


def _truncate_all(migration_engine: Engine) -> None:
    truncate_sql = text(
        "TRUNCATE TABLE plan_approvals, plan_steps, integration_plans, ai_plan_runs, "
        "gap_matrices, capability_maps, repository_sources, service_specifications, "
        "documentation_sections, documentation_sources, audit_events, idempotency_keys, "
        "jobs, integration_cases, workspace_members, workspaces, users "
        "RESTART IDENTITY CASCADE"
    )
    with migration_engine.begin() as conn:
        conn.execute(truncate_sql)


@pytest.fixture()
def p44_world(tmp_path: Path) -> Any:
    base_settings = Settings(_env_file=None)
    migration_url = base_settings.test_migration_database_url
    app_url = base_settings.test_database_url
    assert "iap_test_db" in migration_url and "iap_test_db" in app_url

    cfg = _alembic_config(migration_url)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")

    migrator_engine = create_db_engine(migration_url)
    _truncate_all(migrator_engine)

    try:
        test_settings = Settings(
            _env_file=None,
            app_env="test",
            storage_root=tmp_path / "storage",
            database_url=app_url,
            migration_database_url=migration_url,
            test_database_url=app_url,
            test_migration_database_url=migration_url,
            repo_parse_timeout_seconds=45.0,
            ai_provider="mock",
            ai_model="mock-planner-v1",
            ai_max_validation_attempts=2,
        )
        engine = create_db_engine(app_url, pool_size=8, max_overflow=4)
        session_factory = create_session_factory(engine)
        pwd = hash_password("Phase44Test!123")

        with session_factory() as s:
            dev = User(email="p44-dev@test.local", hashed_password=pwd, full_name="P44 Dev")
            admin = User(email="p44-admin@test.local", hashed_password=pwd, full_name="P44 Admin")
            viewer = User(email="p44-view@test.local", hashed_password=pwd, full_name="P44 View")
            outsider = User(email="p44-out@test.local", hashed_password=pwd, full_name="P44 Out")
            s.add_all([dev, admin, viewer, outsider])
            s.flush()

            ws_alpha = Workspace(name="Alpha P44", slug="alpha-p44", owner_id=admin.id)
            ws_beta = Workspace(name="Beta P44", slug="beta-p44", owner_id=outsider.id)
            s.add_all([ws_alpha, ws_beta])
            s.flush()
            s.add_all(
                [
                    WorkspaceMember(workspace_id=ws_alpha.id, user_id=dev.id, role="developer"),
                    WorkspaceMember(workspace_id=ws_alpha.id, user_id=admin.id, role="admin"),
                    WorkspaceMember(workspace_id=ws_alpha.id, user_id=viewer.id, role="viewer"),
                    WorkspaceMember(workspace_id=ws_beta.id, user_id=outsider.id, role="admin"),
                ]
            )
            s.commit()
            dev_id, admin_id, viewer_id, outsider_id = (
                dev.id,
                admin.id,
                viewer.id,
                outsider.id,
            )
            ws_alpha_id, ws_beta_id = ws_alpha.id, ws_beta.id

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
            "app": app,
            "client": client,
            "settings": test_settings,
            "session_factory": session_factory,
            "app_engine": engine,
            "migrator_engine": migrator_engine,
            "dev_headers": _hdr(dev_id, "p44-dev@test.local", ws_alpha_id),
            "admin_headers": _hdr(admin_id, "p44-admin@test.local", ws_alpha_id),
            "viewer_headers": _hdr(viewer_id, "p44-view@test.local", ws_alpha_id),
            "outsider_headers": _hdr(outsider_id, "p44-out@test.local", ws_beta_id),
            "dev_id": str(dev_id),
            "admin_id": str(admin_id),
        }
        engine.dispose()
    finally:
        os.environ.pop("ALEMBIC_DATABASE_URL", None)
        _truncate_all(migrator_engine)
        migrator_engine.dispose()


def _bootstrap_plan(
    client: TestClient,
    worker: ExecutionWorker,
    dev_h: dict[str, str],
    title: str,
    prefix: str,
    *,
    implementation_fact_key: str | None = None,
) -> str:
    case_res = client.post(
        "/api/v1/integrations",
        headers=dev_h,
        json={"title": title, "goal": "Verify Phase 4.4 approval lifecycle"},
    )
    assert case_res.status_code == 201
    case_id: str = case_res.json()["id"]

    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/documentation",
            headers={**dev_h, "Idempotency-Key": f"{prefix}-doc"},
            files={"file": ("demopay.yaml", _OPENAPI_V1, "application/yaml")},
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/analyse-docs",
            headers={**dev_h, "Idempotency-Key": f"{prefix}-ana-doc"},
        ).status_code
        == 202
    )
    assert worker.run_once()["succeeded"] == 1

    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/repository",
            headers={**dev_h, "Idempotency-Key": f"{prefix}-repo"},
            files={"file": ("repo.zip", _sample_php_zip(), "application/zip")},
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/analyse-repo",
            headers={**dev_h, "Idempotency-Key": f"{prefix}-ana-repo"},
        ).status_code
        == 202
    )
    assert worker.run_once()["succeeded"] == 1

    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/gap-analysis",
            headers={**dev_h, "Idempotency-Key": f"{prefix}-gap"},
        ).status_code
        == 202
    )
    assert worker.run_once()["succeeded"] == 1

    plan_payload: dict[str, Any] = {}
    if implementation_fact_key:
        gaps = client.get(f"/api/v1/integrations/{case_id}/gaps", headers=dev_h)
        assert gaps.status_code == 200, gaps.text
        matrix = gaps.json()["matrix_json"]
        (target,) = [
            row["requirement_id"]
            for row in matrix["items"]
            if row["service_spec_fact"]["fact_key"] == implementation_fact_key
        ]
        plan_payload["implementation_targets"] = [target]
        plan_payload["expected_gap_input_fingerprint"] = matrix["input_fingerprint"]
    submitted = client.post(
        f"/api/v1/integrations/{case_id}/plans",
        headers={**dev_h, "Idempotency-Key": f"{prefix}-plan"},
        json=plan_payload,
    )
    assert submitted.status_code == 202, submitted.text
    assert worker.run_once()["succeeded"] == 1
    return case_id


def test_submission_decisions_ledger_immutability_and_version_history(
    p44_world: dict[str, Any],
) -> None:
    client: TestClient = p44_world["client"]
    settings: Settings = p44_world["settings"]
    session_factory = p44_world["session_factory"]
    migrator_engine: Engine = p44_world["migrator_engine"]
    dev_h: dict[str, str] = p44_world["dev_headers"]
    admin_h: dict[str, str] = p44_world["admin_headers"]
    viewer_h: dict[str, str] = p44_world["viewer_headers"]
    outsider_h: dict[str, str] = p44_world["outsider_headers"]
    worker = ExecutionWorker(settings=settings, session_factory=session_factory, worker_id="p44-w1")

    case_id = _bootstrap_plan(client, worker, dev_h, "Case Review Full", "c1")

    # Cannot decide before submitting
    early_dec = client.post(
        f"/api/v1/integrations/{case_id}/plans/1/decisions",
        headers=admin_h,
        json={"decision": "approved"},
    )
    assert early_dec.status_code == 409

    # RBAC and workspace boundaries on submission
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/plans/1/submit",
            headers={**viewer_h, "Idempotency-Key": "sub-view"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/plans/1/submit",
            headers={**outsider_h, "Idempotency-Key": "sub-out"},
        ).status_code
        == 404
    )

    # Valid submission + idempotent replay + duplicate submission check
    sub1 = client.post(
        f"/api/v1/integrations/{case_id}/plans/1/submit",
        headers={**dev_h, "Idempotency-Key": "sub-v1"},
        json={"note": "Ready for human engineering review."},
    )
    assert sub1.status_code == 200
    assert sub1.headers["X-Idempotency-Replayed"] == "false"
    assert sub1.json()["status"] == "awaiting_approval"
    assert sub1.json()["submitted_by"] == p44_world["dev_id"]
    assert sub1.json()["submitted_at"] is not None

    sub1_replay = client.post(
        f"/api/v1/integrations/{case_id}/plans/1/submit",
        headers={**dev_h, "Idempotency-Key": "sub-v1"},
        json={"note": "Ready for human engineering review."},
    )
    assert sub1_replay.status_code == 200
    assert sub1_replay.headers["X-Idempotency-Replayed"] == "true"

    # Duplicate submission without matching idempotency key fails (409)
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/plans/1/submit",
            headers={**dev_h, "Idempotency-Key": "sub-v1-dup"},
        ).status_code
        == 409
    )

    # Decision validation: viewer forbidden, missing reason on non-approval rejected (422)
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/plans/1/decisions",
            headers=viewer_h,
            json={"decision": "approved"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/plans/1/decisions",
            headers=outsider_h,
            json={"decision": "approved"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/plans/1/decisions",
            headers=admin_h,
            json={"decision": "rejected", "reason": "   "},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/plans/1/decisions",
            headers=admin_h,
            json={"decision": "changes_requested"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/plans/1/decisions",
            headers=admin_h,
            json={
                "decision": "changes_requested",
                "reason": "Clarify step 999",
                "step_comments": [{"step_id": "STEP-NONEXISTENT", "comment": "bad step"}],
            },
        ).status_code
        == 422
    )

    # Record changes_requested with step comment -> resubmit -> approve
    step_id = sub1.json()["steps"][0]["step_id"]
    chg_res = client.post(
        f"/api/v1/integrations/{case_id}/plans/1/decisions",
        headers={**admin_h, "Idempotency-Key": "dec-chg-1"},
        json={
            "decision": "changes_requested",
            "reason": "Document webhook retry window explicitly.",
            "step_comments": [{"step_id": step_id, "comment": "Confirm backoff jitter"}],
        },
    )
    assert chg_res.status_code == 201
    assert chg_res.json()["decision"] == "changes_requested"
    assert chg_res.json()["applicable_to_current_inputs"] is False

    # Decision before resubmission rejected
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/plans/1/decisions",
            headers=admin_h,
            json={"decision": "approved"},
        ).status_code
        == 409
    )

    resub = client.post(
        f"/api/v1/integrations/{case_id}/plans/1/submit",
        headers={**dev_h, "Idempotency-Key": "resub-v1"},
        json={"note": "Clarifications documented."},
    )
    assert resub.status_code == 200
    assert resub.json()["status"] == "awaiting_approval"

    # Mismatched expected_plan_content_hash rejected cleanly
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/plans/1/decisions",
            headers=admin_h,
            json={"decision": "approved", "expected_plan_content_hash": "0" * 64},
        ).status_code
        == 409
    )

    # Valid approval with idempotency replay
    approve_payload = {
        "decision": "approved",
        "reason": "Verified evidence and step ordering.",
        "expected_plan_content_hash": resub.json()["plan_content_hash"],
    }
    app_res = client.post(
        f"/api/v1/integrations/{case_id}/plans/1/decisions",
        headers={**admin_h, "Idempotency-Key": "dec-app-1"},
        json=approve_payload,
    )
    assert app_res.status_code == 201
    assert app_res.headers["X-Idempotency-Replayed"] == "false"
    assert app_res.json()["decision"] == "approved"
    assert app_res.json()["decided_by"] == p44_world["admin_id"]
    assert app_res.json()["applicable_to_current_inputs"] is True
    assert len(app_res.json()["approval_digest"]) == 64

    app_replay = client.post(
        f"/api/v1/integrations/{case_id}/plans/1/decisions",
        headers={**admin_h, "Idempotency-Key": "dec-app-1"},
        json=approve_payload,
    )
    assert app_replay.status_code == 201
    assert app_replay.headers["X-Idempotency-Replayed"] == "true"
    assert app_replay.json()["id"] == app_res.json()["id"]

    # Repeated decision after approval & resubmission of approved plan rejected (409)
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/plans/1/decisions",
            headers=admin_h,
            json={"decision": "rejected", "reason": "Too late"},
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/plans/1/submit",
            headers=dev_h,
        ).status_code
        == 409
    )

    # Case is now APPROVED without creating any execution jobs
    case_after = client.get(f"/api/v1/integrations/{case_id}", headers=viewer_h).json()
    assert case_after["status"] == "approved"
    assert case_after["active_plan_version"] == 1
    with session_factory() as s:
        jobs_list = s.scalars(select(Job).where(Job.case_id == uuid.UUID(case_id))).all()
        assert {j.job_type for j in jobs_list} == {
            "analyse_docs",
            "analyse_repo",
            "analyse_gaps",
            "generate_plan",
        }

        # Verify ledger rows cannot be updated or deleted by iap_app OR even migrator trigger
        with pytest.raises(ProgrammingError):
            s.execute(text("UPDATE plan_approvals SET decision = 'rejected'"))
        s.rollback()
        with pytest.raises(ProgrammingError):
            s.execute(text("DELETE FROM plan_approvals"))
        s.rollback()

    with migrator_engine.begin() as mconn, pytest.raises(DBAPIError, match="immutable"):
        mconn.execute(text("UPDATE plan_approvals SET decision = 'rejected'"))
    with migrator_engine.begin() as mconn, pytest.raises(DBAPIError, match="immutable"):
        mconn.execute(text("DELETE FROM plan_approvals"))

    # Generating Plan v2 preserves approved v1 history and NEVER carries approval to v2
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/plans",
            headers={**dev_h, "Idempotency-Key": "c1-plan-v2"},
        ).status_code
        == 202
    )
    assert worker.run_once()["succeeded"] == 1

    v2 = client.get(f"/api/v1/integrations/{case_id}/plans/current", headers=viewer_h).json()
    assert v2["version"] == 2
    assert v2["status"] == "ready_for_review"
    assert v2["approval_applicable_to_current_inputs"] is False
    assert v2["approvals"] == []

    v1_hist = client.get(f"/api/v1/integrations/{case_id}/plans/1", headers=viewer_h).json()
    assert v1_hist["status"] == "approved"
    assert v1_hist["is_current"] is False
    assert v1_hist["approval_applicable_to_current_inputs"] is False
    assert len(v1_hist["approvals"]) == 2

    # Submitting or deciding superseded v1 fails cleanly (409)
    assert (
        client.post(f"/api/v1/integrations/{case_id}/plans/1/submit", headers=dev_h).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/plans/1/decisions",
            headers=admin_h,
            json={"decision": "approved"},
        ).status_code
        == 409
    )

    # Rejection flow on Plan v2 prevents further decision or resubmission on v2
    assert (
        client.post(f"/api/v1/integrations/{case_id}/plans/2/submit", headers=dev_h).status_code
        == 200
    )
    rej = client.post(
        f"/api/v1/integrations/{case_id}/plans/2/decisions",
        headers=admin_h,
        json={"decision": "rejected", "reason": "Missing idempotency backoff details."},
    )
    assert rej.status_code == 201
    assert rej.json()["decision"] == "rejected"
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/plans/2/decisions",
            headers=admin_h,
            json={"decision": "approved"},
        ).status_code
        == 409
    )
    assert (
        client.post(f"/api/v1/integrations/{case_id}/plans/2/submit", headers=dev_h).status_code
        == 409
    )

    # Verify dedicated GET /decisions history endpoint and full lifecycle audit events
    dec_hist = client.get(f"/api/v1/integrations/{case_id}/plans/1/decisions", headers=viewer_h)
    assert dec_hist.status_code == 200
    assert dec_hist.json()["total"] == 2
    assert dec_hist.json()["plan_status"] == "approved"
    assert dec_hist.json()["approval_applicable_to_current_inputs"] is False

    with session_factory() as s:
        case1_events = set(
            s.scalars(
                select(AuditEvent.event_type).where(AuditEvent.case_id == uuid.UUID(case_id))
            ).all()
        )
        assert {
            "plan.submitted",
            "plan.resubmitted",
            "plan.approved",
            "plan.rejected",
            "plan.changes_requested",
            "plan.approval_failed",
        }.issubset(case1_events)


def _read_report(client: TestClient, url: str, headers: dict[str, str], filename: str) -> str:
    response = client.get(url, headers=headers)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    assert response.headers["content-disposition"] == f'attachment; filename="{filename}"'
    assert response.headers["cache-control"] == "private, no-store"
    document = Document(io.BytesIO(response.content))
    if filename.startswith("implementation-plan-"):
        assert document.tables
        for table in document.tables:
            assert table.rows[0]._tr.xpath("./w:trPr/w:tblHeader")
            assert all(row._tr.xpath("./w:trPr/w:cantSplit") for row in table.rows)
            assert all(cell.paragraphs[0].paragraph_format.keep_with_next
                       for cell in table.rows[0].cells)
    return "\n".join(p.text for p in document.paragraphs)


def test_stale_invalidation_after_approval_and_approval_time_concurrency(
    p44_world: dict[str, Any],
) -> None:
    client: TestClient = p44_world["client"]
    settings: Settings = p44_world["settings"]
    session_factory = p44_world["session_factory"]
    dev_h: dict[str, str] = p44_world["dev_headers"]
    admin_h: dict[str, str] = p44_world["admin_headers"]
    viewer_h: dict[str, str] = p44_world["viewer_headers"]
    worker = ExecutionWorker(settings=settings, session_factory=session_factory, worker_id="p44-w2")

    # --- Case A: Post-approval doc update, repo update & GapMatrix replacement invalidations ---
    case_stale = _bootstrap_plan(client, worker, dev_h, "Case Stale Approval", "cs")
    assert (
        client.post(f"/api/v1/integrations/{case_stale}/plans/1/submit", headers=dev_h).status_code
        == 200
    )
    app1 = client.post(
        f"/api/v1/integrations/{case_stale}/plans/1/decisions",
        headers=admin_h,
        json={"decision": "approved"},
    )
    assert app1.status_code == 201
    assert app1.json()["applicable_to_current_inputs"] is True

    prefix = f"/api/v1/integrations/{case_stale}"
    outsider_h = p44_world["outsider_headers"]
    for resource in ("gaps", "plans"):
        assert client.get(f"{prefix}/{resource}/1/report.docx").status_code == 401
        assert (
            client.get(f"{prefix}/{resource}/1/report.docx", headers=outsider_h).status_code == 404
        )
        assert (
            client.get(f"{prefix}/{resource}/99/report.docx", headers=viewer_h).status_code == 404
        )
    initial_gap = _read_report(
        client, f"{prefix}/gaps/1/report.docx", viewer_h, "gap-analysis-v1.docx"
    )
    initial_plan = _read_report(
        client, f"{prefix}/plans/1/report.docx", viewer_h, "implementation-plan-v1.docx"
    )
    assert "Version 1" in initial_gap and "DemoPay API" in initial_gap
    assert "Version 1" in initial_plan and "Based on Gap Analysis v1." in initial_plan
    assert "Not estimated" in initial_plan and "Approved" in initial_plan
    markdown_url = f"{prefix}/plans/1/report.md"
    assert client.get(markdown_url).status_code == 401
    assert client.get(markdown_url, headers=outsider_h).status_code == 404
    exported = client.get(markdown_url, headers=viewer_h)
    assert exported.status_code == 200
    assert exported.headers["content-type"].startswith("text/markdown")
    assert "implementation-plan-v1.md" in exported.headers["content-disposition"]
    assert exported.text.count("\n## ") == 18
    for heading in ("Analysis limits", "Deployment uncertainty"):
        assert exported.text.count(f"\n## {heading}\n") == 1
    for title in ("Requirement traceability", "Ordered implementation steps", "Testing strategy"):
        assert title in exported.text and title in initial_plan

    # Doc upload invalidates active approved Plan v1 while keeping PlanApproval immutable
    assert (
        client.post(
            f"/api/v1/integrations/{case_stale}/documentation",
            headers={**dev_h, "Idempotency-Key": "cs-doc2"},
            files={"file": ("demopay-v2.yaml", _OPENAPI_V2, "application/yaml")},
        ).status_code
        == 201
    )
    stale_case_res = client.get(f"/api/v1/integrations/{case_stale}", headers=viewer_h).json()
    assert stale_case_res["status"] == "stale"
    assert stale_case_res["active_plan_version"] is None

    v1_after_doc = client.get(f"/api/v1/integrations/{case_stale}/plans/1", headers=viewer_h).json()
    assert v1_after_doc["status"] == "stale"
    assert v1_after_doc["is_stale"] is True
    assert v1_after_doc["approval_applicable_to_current_inputs"] is False
    assert len(v1_after_doc["approvals"]) == 1
    assert v1_after_doc["approvals"][0]["decision"] == "approved"
    assert v1_after_doc["approvals"][0]["applicable_to_current_inputs"] is False

    # Re-analyse docs + gaps -> Plan v2 -> submit -> approve -> repo upload invalidates v2
    assert (
        client.post(
            f"/api/v1/integrations/{case_stale}/analyse-docs",
            headers={**dev_h, "Idempotency-Key": "cs-ana-doc2"},
        ).status_code
        == 202
    )
    assert worker.run_once()["succeeded"] == 1
    assert (
        client.post(
            f"/api/v1/integrations/{case_stale}/gap-analysis",
            headers={**dev_h, "Idempotency-Key": "cs-gap2"},
        ).status_code
        == 202
    )
    assert worker.run_once()["succeeded"] == 1
    assert (
        client.post(
            f"/api/v1/integrations/{case_stale}/plans",
            headers={**dev_h, "Idempotency-Key": "cs-plan2"},
        ).status_code
        == 202
    )
    assert worker.run_once()["succeeded"] == 1
    assert (
        client.post(f"/api/v1/integrations/{case_stale}/plans/2/submit", headers=dev_h).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_stale}/plans/2/decisions",
            headers=admin_h,
            json={"decision": "approved"},
        ).status_code
        == 201
    )
    current_gaps = client.get(f"{prefix}/gaps", headers=viewer_h)
    assert current_gaps.status_code == 200, current_gaps.text
    gap_v2_json = current_gaps.json()["matrix_json"]
    assert (
        client.post(
            f"/api/v1/integrations/{case_stale}/repository",
            headers={**dev_h, "Idempotency-Key": "cs-repo2"},
            files={"file": ("repo-v2.zip", _sample_php_zip_v2(), "application/zip")},
        ).status_code
        == 201
    )
    gap_v1 = _read_report(client, f"{prefix}/gaps/1/report.docx", viewer_h, "gap-analysis-v1.docx")
    gap_v2 = _read_report(client, f"{prefix}/gaps/2/report.docx", viewer_h, "gap-analysis-v2.docx")
    plan_v1 = _read_report(
        client, f"{prefix}/plans/1/report.docx", viewer_h, "implementation-plan-v1.docx"
    )
    plan_v2 = _read_report(
        client, f"{prefix}/plans/2/report.docx", viewer_h, "implementation-plan-v2.docx"
    )
    assert "/v1/refunds" not in gap_v1 and "/v1/refunds" in gap_v2
    # The new operation has no outbound caller in the pinned repository.
    # Reports must disclose it, but no implementation may target it.
    assert "/v1/refunds" not in plan_v1 and "POST /v1/refunds" in plan_v2
    refund_requirements = {
        row["requirement_id"]
        for row in gap_v2_json["items"]
        if row["service_spec_fact"]["fact_key"].startswith("POST /v1/refunds")
    }
    assert refund_requirements
    plan_v2_json = client.get(f"{prefix}/plans/2", headers=viewer_h).json()["plan_json"]
    assert all(rid in plan_v2 for rid in refund_requirements)
    assert refund_requirements.isdisjoint(
        rid for step in plan_v2_json["api_integration_steps"]
        for rid in step["target_requirement_ids"]
    )
    assert refund_requirements <= {
        row["requirement_id"]
        for row in plan_v2_json["plan_review"]["dispositions"]
        if row["kind"] == "investigation"
    }
    assert "Version 1" in plan_v1 and "Based on Gap Analysis v1." in plan_v1
    assert "Version 2" in plan_v2 and "Based on Gap Analysis v2." in plan_v2
    assert all("Outdated" in report for report in (gap_v1, gap_v2, plan_v1, plan_v2))
    assert all(
        "Target application  repo.zip" in report for report in (gap_v1, gap_v2, plan_v1, plan_v2)
    )

    v2_after_repo = client.get(
        f"/api/v1/integrations/{case_stale}/plans/2", headers=viewer_h
    ).json()
    assert v2_after_repo["status"] == "stale"
    assert v2_after_repo["is_stale"] is True
    assert v2_after_repo["approval_applicable_to_current_inputs"] is False

    # Stale plan submission & decision rejected cleanly
    assert (
        client.post(f"/api/v1/integrations/{case_stale}/plans/2/submit", headers=dev_h).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_stale}/plans/2/decisions",
            headers=admin_h,
            json={"decision": "approved"},
        ).status_code
        == 409
    )

    # --- Case B: Concurrent approval vs concurrent approval, AND GapMatrix mismatch at decision ---
    case_conc = _bootstrap_plan(client, worker, dev_h, "Case Concurrency", "cc")
    assert (
        client.post(f"/api/v1/integrations/{case_conc}/plans/1/submit", headers=dev_h).status_code
        == 200
    )

    # 1) Same Idempotency-Key concurrent race -> both succeed cleanly, 1 ledger row
    def _post_decision(key: str, payload: dict[str, Any]) -> int:
        return client.post(
            f"/api/v1/integrations/{case_conc}/plans/1/decisions",
            headers={**admin_h, "Idempotency-Key": key},
            json=payload,
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_a = pool.submit(_post_decision, "same-idem-key", {"decision": "approved"})
        f_b = pool.submit(_post_decision, "same-idem-key", {"decision": "approved"})
        assert f_a.result() == 201 and f_b.result() == 201

    with session_factory() as s:
        cnt_conc = len(
            s.scalars(
                select(PlanApproval).where(PlanApproval.case_id == uuid.UUID(case_conc))
            ).all()
        )
        assert cnt_conc == 1

    # 2) Two DIFFERENT idempotency keys racing on a fresh submitted plan -> 1 wins (201), 1 (409)
    case_race2 = _bootstrap_plan(client, worker, dev_h, "Case Race Two Keys", "cr2")
    assert (
        client.post(f"/api/v1/integrations/{case_race2}/plans/1/submit", headers=dev_h).status_code
        == 200
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(
            _post_decision_for_case := (
                lambda k, d: (
                    client.post(
                        f"/api/v1/integrations/{case_race2}/plans/1/decisions",
                        headers={**admin_h, "Idempotency-Key": k},
                        json=d,
                    ).status_code
                )
            ),
            "race-k1",
            {"decision": "approved"},
        )
        f2 = pool.submit(
            _post_decision_for_case,
            "race-k2",
            {"decision": "rejected", "reason": "Racing rejection"},
        )
        statuses = sorted([f1.result(), f2.result()])
    assert statuses == [201, 409]
    with session_factory() as s:
        assert (
            len(
                s.scalars(
                    select(PlanApproval).where(PlanApproval.case_id == uuid.UUID(case_race2))
                ).all()
            )
            == 1
        )

    # 3) Concurrent approval vs doc upload / GapMatrix replacement
    case_doc_race = _bootstrap_plan(client, worker, dev_h, "Case Doc Upload Race", "cdr")
    assert (
        client.post(
            f"/api/v1/integrations/{case_doc_race}/plans/1/submit", headers=dev_h
        ).status_code
        == 200
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        fut_doc = pool.submit(
            lambda: (
                client.post(
                    f"/api/v1/integrations/{case_doc_race}/documentation",
                    headers={**dev_h, "Idempotency-Key": "cdr-doc2"},
                    files={"file": ("demopay-v2.yaml", _OPENAPI_V2, "application/yaml")},
                ).status_code
            )
        )
        fut_dec = pool.submit(
            lambda: (
                client.post(
                    f"/api/v1/integrations/{case_doc_race}/plans/1/decisions",
                    headers={**admin_h, "Idempotency-Key": "cdr-dec"},
                    json={"decision": "approved"},
                ).status_code
            )
        )
        doc_code = fut_doc.result()
        dec_code = fut_dec.result()
    assert doc_code == 201
    assert dec_code in {201, 409}
    # After both settle, Plan v1 MUST be stale regardless of which finished first!
    v1_cdr = client.get(f"/api/v1/integrations/{case_doc_race}/plans/1", headers=viewer_h).json()
    assert v1_cdr["status"] == "stale"
    assert v1_cdr["approval_applicable_to_current_inputs"] is False

    # 4) Explicit GapMatrix fingerprint mismatch discovered at decision time marks stale & 409s
    case_gm = _bootstrap_plan(client, worker, dev_h, "Case GapMatrix Drift", "cgm")
    assert (
        client.post(f"/api/v1/integrations/{case_gm}/plans/1/submit", headers=dev_h).status_code
        == 200
    )
    with session_factory() as s:
        gap_row = s.scalars(
            select(GapMatrixRecord).where(GapMatrixRecord.case_id == uuid.UUID(case_gm))
        ).one()
        gap_row.input_fingerprint = "f" * 64
        s.commit()

    drift_resp = client.post(
        f"/api/v1/integrations/{case_gm}/plans/1/decisions",
        headers=admin_h,
        json={"decision": "approved"},
    )
    assert drift_resp.status_code == 409
    v1_gm = client.get(f"/api/v1/integrations/{case_gm}/plans/1", headers=viewer_h).json()
    assert v1_gm["status"] == "stale"

    # 5) GapMatrix replacement via AnalyseGapsHandler invalidates previously approved plan
    case_gm_rep = _bootstrap_plan(client, worker, dev_h, "Case Gap Replacement", "cgr")
    assert (
        client.post(f"/api/v1/integrations/{case_gm_rep}/plans/1/submit", headers=dev_h).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_gm_rep}/plans/1/decisions",
            headers=admin_h,
            json={"decision": "approved"},
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_gm_rep}/gap-analysis",
            headers={**dev_h, "Idempotency-Key": "cgr-gap2"},
        ).status_code
        == 202
    )
    bumped_settings = settings.model_copy(update={"gap_rules_version": "gap-rules-2.0"})
    ExecutionWorker(
        settings=bumped_settings, session_factory=session_factory, worker_id="p44-bump"
    ).run_once()
    v1_cgr = client.get(f"/api/v1/integrations/{case_gm_rep}/plans/1", headers=viewer_h).json()
    assert v1_cgr["status"] == "stale"
    assert v1_cgr["approval_applicable_to_current_inputs"] is False

    # Verify required stale/approval audit events recorded cleanly
    with session_factory() as s:
        recorded_events = set(s.scalars(select(AuditEvent.event_type)).all())
        assert {
            "plan.submitted",
            "plan.approved",
            "plan.approval_failed",
            "plan.approval_invalidated",
            "plan.invalidated",
        }.issubset(recorded_events)
