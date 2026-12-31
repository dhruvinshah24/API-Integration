"""PostgreSQL + Worker + API integration tests for Phase 4.3 IntegrationPlan lifecycle."""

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
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from alembic import command
from app.core.config import Settings, get_settings
from app.core.security import create_access_token, hash_password
from app.db.models import (
    AiPlanRun,
    AuditEvent,
    GapMatrixRecord,
    IntegrationCase,
    IntegrationPlan,
    Job,
    PlanStep,
    User,
    Workspace,
    WorkspaceMember,
)
from app.db.session import create_db_engine, create_session_factory, get_db
from app.main import create_app
from app.schemas.job import JobType
from app.services.ai import AITimeoutError, MockAIProvider
from app.worker.handlers.generate_plan import GeneratePlanHandler
from app.worker.runner import ExecutionWorker, build_default_registry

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


@pytest.fixture()
def p43_world(tmp_path: Path) -> Any:
    base_settings = Settings(_env_file=None)
    migration_url = base_settings.test_migration_database_url
    app_url = base_settings.test_database_url
    assert "iap_test_db" in migration_url and "iap_test_db" in app_url

    cfg = _alembic_config(migration_url)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")

    truncate_sql = text(
        "TRUNCATE TABLE plan_steps, integration_plans, ai_plan_runs, gap_matrices, "
        "capability_maps, repository_sources, service_specifications, "
        "documentation_sections, documentation_sources, audit_events, idempotency_keys, "
        "jobs, integration_cases, workspace_members, workspaces, users RESTART IDENTITY CASCADE"
    )
    with create_db_engine(migration_url).begin() as conn:
        conn.execute(truncate_sql)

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
        engine = create_db_engine(app_url)
        session_factory = create_session_factory(engine)
        pwd = hash_password("Phase43Test!123")

        with session_factory() as s:
            dev = User(email="p43-dev@test.local", hashed_password=pwd, full_name="P43 Dev")
            viewer = User(email="p43-view@test.local", hashed_password=pwd, full_name="P43 View")
            outsider = User(email="p43-out@test.local", hashed_password=pwd, full_name="P43 Out")
            s.add_all([dev, viewer, outsider])
            s.flush()

            ws_alpha = Workspace(name="Alpha P43", slug="alpha-p43", owner_id=dev.id)
            ws_beta = Workspace(name="Beta P43", slug="beta-p43", owner_id=outsider.id)
            s.add_all([ws_alpha, ws_beta])
            s.flush()
            s.add_all(
                [
                    WorkspaceMember(workspace_id=ws_alpha.id, user_id=dev.id, role="developer"),
                    WorkspaceMember(workspace_id=ws_alpha.id, user_id=viewer.id, role="viewer"),
                    WorkspaceMember(workspace_id=ws_beta.id, user_id=outsider.id, role="admin"),
                ]
            )
            case_a = IntegrationCase(
                workspace_id=ws_alpha.id,
                created_by=dev.id,
                title="Phase 4.3 Plan Case",
                goal="Generate structured IntegrationPlans from GapMatrix",
            )
            s.add(case_a)
            s.commit()
            dev_id, viewer_id, outsider_id = dev.id, viewer.id, outsider.id
            ws_alpha_id, ws_beta_id = ws_alpha.id, ws_beta.id
            case_id = str(case_a.id)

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
            "dev_headers": _hdr(dev_id, "p43-dev@test.local", ws_alpha_id),
            "viewer_headers": _hdr(viewer_id, "p43-view@test.local", ws_alpha_id),
            "outsider_headers": _hdr(outsider_id, "p43-out@test.local", ws_beta_id),
            "case_id": case_id,
        }
        engine.dispose()
    finally:
        os.environ.pop("ALEMBIC_DATABASE_URL", None)
        with create_db_engine(migration_url).begin() as conn:
            conn.execute(truncate_sql)


def _sample_php_zip() -> bytes:
    return _make_php_zip(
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
                b'{"name": "acme/demo", "require": {"php": "^8.2", "laravel/framework": "^11.0"}}',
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
                b"    $request->validate(['customer_id' => 'required']);\n"
                b"    \\Illuminate\\Support\\Facades\\Http::post("
                b"'https://api.demopay.test/v1/orders', "
                b"['customer_id' => $request->input('customer_id')]);\n"
                b"    return response()->json(['ok' => true], 201);\n"
                b"  }\n"
                b"  public function refund(Request $request) {\n"
                b"    \\Illuminate\\Support\\Facades\\Http::post("
                b"'https://api.demopay.test/v1/refunds');\n"
                b"    return response()->json(['refunded' => true], 201);\n"
                b"  }\n"
                b"}\n",
            ),
        ]
    )


def _run_docs_and_repo_and_gaps(
    client: TestClient,
    worker: ExecutionWorker,
    dev_h: dict[str, str],
    case_id: str,
    openapi_bytes: bytes,
    repo_zip: bytes,
    suffix: str,
) -> None:
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/documentation",
            headers={**dev_h, "Idempotency-Key": f"doc-{suffix}"},
            files={"file": ("demopay.yaml", openapi_bytes, "application/yaml")},
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/analyse-docs",
            headers={**dev_h, "Idempotency-Key": f"ana-doc-{suffix}"},
        ).status_code
        == 202
    )
    assert worker.run_once()["succeeded"] == 1

    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/repository",
            headers={**dev_h, "Idempotency-Key": f"repo-{suffix}"},
            files={"file": ("repo.zip", repo_zip, "application/zip")},
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/analyse-repo",
            headers={**dev_h, "Idempotency-Key": f"ana-repo-{suffix}"},
        ).status_code
        == 202
    )
    assert worker.run_once()["succeeded"] == 1

    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/gap-analysis",
            headers={**dev_h, "Idempotency-Key": f"gap-{suffix}"},
        ).status_code
        == 202
    )
    assert worker.run_once()["succeeded"] == 1


def test_plan_lifecycle_versioning_failures_concurrency_rbac_and_staleness(
    p43_world: dict[str, Any],
) -> None:
    client: TestClient = p43_world["client"]
    settings: Settings = p43_world["settings"]
    session_factory = p43_world["session_factory"]
    dev_h: dict[str, str] = p43_world["dev_headers"]
    viewer_h: dict[str, str] = p43_world["viewer_headers"]
    outsider_h: dict[str, str] = p43_world["outsider_headers"]
    case_id: str = p43_world["case_id"]
    worker = ExecutionWorker(settings=settings, session_factory=session_factory, worker_id="p43-w")

    # 1. Missing GapMatrix blocks plan generation (422); RBAC & workspace checks enforced
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/plans",
            headers={**dev_h, "Idempotency-Key": "plan-early"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/plans",
            headers={**viewer_h, "Idempotency-Key": "plan-viewer"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/plans",
            headers={**outsider_h, "Idempotency-Key": "plan-outsider"},
        ).status_code
        == 404
    )
    assert (
        client.get(f"/api/v1/integrations/{case_id}/plans", headers=outsider_h).status_code
        == 404
    )

    # 2. Full Docs -> Repo -> GapMatrix pipeline before first plan generation
    _run_docs_and_repo_and_gaps(
        client, worker, dev_h, case_id, _OPENAPI_V1, _sample_php_zip(), "v1"
    )

    # 3. Enqueue generate_plan idempotently and run worker
    p1 = client.post(
        f"/api/v1/integrations/{case_id}/plans",
        headers={**dev_h, "Idempotency-Key": "plan-gen-1"},
    )
    assert p1.status_code == 202
    assert p1.headers["X-Idempotency-Replayed"] == "false"
    assert p1.json()["job_type"] == JobType.GENERATE_PLAN.value

    p1_replay = client.post(
        f"/api/v1/integrations/{case_id}/plans",
        headers={**dev_h, "Idempotency-Key": "plan-gen-1"},
    )
    assert p1_replay.status_code == 202
    assert p1_replay.headers["X-Idempotency-Replayed"] == "true"
    assert p1_replay.json()["id"] == p1.json()["id"]

    assert worker.run_once()["succeeded"] == 1

    # Verify Case -> PLAN_READY, active_plan_version = 1, PlanStep rows, AiPlanRun linked
    case_res = client.get(f"/api/v1/integrations/{case_id}", headers=viewer_h).json()
    assert case_res["status"] == "plan_ready"
    assert case_res["current_stage"] == 6
    assert case_res["active_plan_version"] == 1

    cur_plan_res = client.get(f"/api/v1/integrations/{case_id}/plans/current", headers=viewer_h)
    assert cur_plan_res.status_code == 200
    plan_v1 = cur_plan_res.json()
    assert plan_v1["version"] == 1
    assert plan_v1["status"] == "ready_for_review"
    assert plan_v1["is_current"] is True
    assert plan_v1["provider"] == "mock"
    assert plan_v1["prompt_template_version"] == "v1.2.0"
    assert len(plan_v1["steps"]) >= 1
    assert plan_v1["plan_json"]["executive_summary"]
    assert plan_v1["ai_plan_run_id"] is not None

    with session_factory() as s:
        run_row = s.get(AiPlanRun, uuid.UUID(plan_v1["ai_plan_run_id"]))
        assert run_row is not None
        assert run_row.integration_plan_id == uuid.UUID(plan_v1["id"])
        assert run_row.integration_plan_version == 1
        step_rows = s.scalars(
            select(PlanStep).where(PlanStep.plan_id == uuid.UUID(plan_v1["id"]))
        ).all()
        assert len(step_rows) == len(plan_v1["steps"])

    # 4. Failed generation (timeout / invalid JSON / fabricated provenance) preserves Plan v1
    bad_registry_timeout = build_default_registry(
        settings=settings, session_factory=session_factory
    )
    bad_registry_timeout.register(
        JobType.GENERATE_PLAN.value,
        GeneratePlanHandler(
            settings=settings,
            session_factory=session_factory,
            provider=MockAIProvider(
                custom_error=AITimeoutError("Simulated timeout with Bearer canarysecret123")
            ),
        ),
    )
    timeout_job_resp = client.post(
        f"/api/v1/integrations/{case_id}/plans",
        headers={**dev_h, "Idempotency-Key": "plan-gen-timeout"},
        json={"max_attempts": 1},
    )
    assert timeout_job_resp.status_code == 202
    w_timeout = ExecutionWorker(
        settings=settings,
        session_factory=session_factory,
        registry=bad_registry_timeout,
        worker_id="p43-timeout",
    )
    assert w_timeout.run_once()["failed_or_requeued"] == 1
    with session_factory() as s:
        failed_job = s.get(Job, uuid.UUID(timeout_job_resp.json()["id"]))
        assert failed_job is not None and failed_job.status == "failed"

    # Provenance failure preserves Plan v1 intact too
    bad_registry_prov = build_default_registry(settings=settings, session_factory=session_factory)
    bad_registry_prov.register(
        JobType.GENERATE_PLAN.value,
        GeneratePlanHandler(
            settings=settings,
            session_factory=session_factory,
            provider=MockAIProvider(scripted_responses=['{"wrong": true}', '{"wrong": true}']),
        ),
    )
    bad_job_resp = client.post(
        f"/api/v1/integrations/{case_id}/plans",
        headers={**dev_h, "Idempotency-Key": "plan-gen-bad-schema"},
        json={"max_attempts": 1},
    )
    assert bad_job_resp.status_code == 202
    ExecutionWorker(
        settings=settings,
        session_factory=session_factory,
        registry=bad_registry_prov,
        worker_id="p43-bad",
    ).run_once()

    still_v1 = client.get(f"/api/v1/integrations/{case_id}/plans/current", headers=viewer_h).json()
    assert still_v1["version"] == 1
    assert still_v1["status"] == "ready_for_review"

    # 5. Concurrent plan generation creates Plan v2 and v3 cleanly with single current row
    c_job1 = client.post(
        f"/api/v1/integrations/{case_id}/plans",
        headers={**dev_h, "Idempotency-Key": "plan-conc-1"},
    )
    c_job2 = client.post(
        f"/api/v1/integrations/{case_id}/plans",
        headers={**dev_h, "Idempotency-Key": "plan-conc-2"},
    )
    assert c_job1.status_code == 202 and c_job2.status_code == 202

    def _run_worker(wid: str) -> dict[str, int]:
        return ExecutionWorker(
            settings=settings, session_factory=session_factory, worker_id=wid
        ).run_once()

    with ThreadPoolExecutor(max_workers=2) as pool:
        r1 = pool.submit(_run_worker, "p43-cw-1")
        r2 = pool.submit(_run_worker, "p43-cw-2")
        res1, res2 = r1.result(), r2.result()
    assert res1["succeeded"] + res2["succeeded"] == 2

    list_res = client.get(f"/api/v1/integrations/{case_id}/plans", headers=viewer_h).json()
    assert list_res["total"] == 3
    assert list_res["current_version"] == 3
    assert [item["version"] for item in list_res["items"]] == [3, 2, 1]
    assert [item["status"] for item in list_res["items"]] == [
        "ready_for_review",
        "superseded",
        "superseded",
    ]
    # Historical version 1 remains fetchable
    v1_hist = client.get(f"/api/v1/integrations/{case_id}/plans/1", headers=viewer_h)
    assert v1_hist.status_code == 200

    # 6. Stale invalidation after documentation update
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/documentation",
            headers={**dev_h, "Idempotency-Key": "doc-update-stale"},
            files={"file": ("demopay-v2.yaml", _OPENAPI_V2, "application/yaml")},
        ).status_code
        == 201
    )
    # Case must now be STALE, Plan v3 stale, active_plan_version None, GET /plans/current -> 404
    stale_case = client.get(f"/api/v1/integrations/{case_id}", headers=viewer_h).json()
    assert stale_case["status"] == "stale"
    assert stale_case["active_plan_version"] is None
    assert (
        client.get(f"/api/v1/integrations/{case_id}/plans/current", headers=viewer_h).status_code
        == 404
    )
    # Historical version 3 still visible as stale
    v3_stale = client.get(f"/api/v1/integrations/{case_id}/plans/3", headers=viewer_h).json()
    assert v3_stale["status"] == "stale"
    assert v3_stale["is_current"] is False

    # Generating plan while GapMatrix is stale must be rejected (422)
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/plans",
            headers={**dev_h, "Idempotency-Key": "plan-blocked-stale"},
        ).status_code
        == 422
    )

    # Re-analyse docs + run gap analysis -> GAPS_IDENTIFIED -> regenerate Plan v4
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/analyse-docs",
            headers={**dev_h, "Idempotency-Key": "ana-doc-v2"},
        ).status_code
        == 202
    )
    assert worker.run_once()["succeeded"] == 1
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/gap-analysis",
            headers={**dev_h, "Idempotency-Key": "gap-v2"},
        ).status_code
        == 202
    )
    assert worker.run_once()["succeeded"] == 1
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/plans",
            headers={**dev_h, "Idempotency-Key": "plan-gen-4"},
        ).status_code
        == 202
    )
    assert worker.run_once()["succeeded"] == 1

    # 7. Stale invalidation after repository snapshot update
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/repository",
            headers={**dev_h, "Idempotency-Key": "repo-update-stale"},
            files={"file": ("repo-v2.zip", _sample_php_zip_v2(), "application/zip")},
        ).status_code
        == 201
    )
    v4_stale = client.get(f"/api/v1/integrations/{case_id}/plans/4", headers=viewer_h).json()
    assert v4_stale["status"] == "stale"
    assert (
        client.get(f"/api/v1/integrations/{case_id}/plans/current", headers=viewer_h).status_code
        == 404
    )

    # 8. Concurrent source upload mid-AI call aborts stale plan write cleanly
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/analyse-repo",
            headers={**dev_h, "Idempotency-Key": "ana-repo-v2"},
        ).status_code
        == 202
    )
    assert worker.run_once()["succeeded"] == 1
    assert (
        client.post(
            f"/api/v1/integrations/{case_id}/gap-analysis",
            headers={**dev_h, "Idempotency-Key": "gap-v3"},
        ).status_code
        == 202
    )
    assert worker.run_once()["succeeded"] == 1

    def _mutating_mid_ai_call(req: Any, _idx: int) -> str:
        # Simulate new doc upload while AI generation is in flight
        resp_mid = client.post(
            f"/api/v1/integrations/{case_id}/documentation",
            headers={**dev_h, "Idempotency-Key": "doc-race-mid-ai"},
            files={
                "file": (
                    "demopay-v3.yaml",
                    _OPENAPI_V2 + b"\n# extra change\n",
                    "application/yaml",
                )
            },
        )
        assert resp_mid.status_code == 201
        return MockAIProvider().generate_structured_json(req).raw_text

    race_registry = build_default_registry(settings=settings, session_factory=session_factory)
    race_registry.register(
        JobType.GENERATE_PLAN.value,
        GeneratePlanHandler(
            settings=settings,
            session_factory=session_factory,
            provider=MockAIProvider(scripted_responses=[_mutating_mid_ai_call]),
        ),
    )
    race_job = client.post(
        f"/api/v1/integrations/{case_id}/plans",
        headers={**dev_h, "Idempotency-Key": "plan-race-mid-ai"},
        json={"max_attempts": 1},
    )
    assert race_job.status_code == 202
    assert (
        ExecutionWorker(
            settings=settings,
            session_factory=session_factory,
            registry=race_registry,
            worker_id="p43-race",
        ).run_once()["failed_or_requeued"]
        == 1
    )

    with session_factory() as s:
        race_job_row = s.get(Job, uuid.UUID(race_job.json()["id"]))
        assert race_job_row is not None and race_job_row.status == "failed"
        plan_events = list(
            s.scalars(
                select(AuditEvent.event_type)
                .where(
                    AuditEvent.case_id == uuid.UUID(case_id),
                    AuditEvent.event_type.in_(
                        ["plan.generated", "plan.invalidated", "plan.generation_failed"]
                    ),
                )
            ).all()
        )
        assert "plan.generated" in plan_events
        assert "plan.invalidated" in plan_events
        assert "plan.generation_failed" in plan_events
        gaps_v = list(
            s.scalars(
                select(GapMatrixRecord.version).where(
                    GapMatrixRecord.case_id == uuid.UUID(case_id)
                )
            ).all()
        )
        assert len(gaps_v) == 3
        plans = list(
            s.scalars(
                select(IntegrationPlan).where(IntegrationPlan.case_id == uuid.UUID(case_id))
            ).all()
        )
        assert len(plans) == 4
