"""Docker AST + GenericPhpAdapter integration tests for Phase 3.3 fixtures 11..18."""

from __future__ import annotations

import io
import json
import os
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
    IntegrationCase,
    Job,
    RepositorySource,
    User,
    Workspace,
    WorkspaceMember,
)
from app.db.session import create_db_engine, create_session_factory, get_db
from app.main import create_app
from app.schemas.capability_map import CapabilityMap, PhpAstScannerResult
from app.schemas.job import JobStatus, JobType
from app.services.analysis import (
    AstOutputLimitExceededError,
    AstRunnerTransientError,
    AstRunnerValidationError,
    DockerPhpAstRunner,
    GenericPhpAdapter,
    PhpAstRunner,
    inspect_composer_manifest,
    inspect_static_config_files,
)
from app.worker.handlers.analyse_repo import AnalyseRepoHandler
from app.worker.registry import JobHandlerRegistry
from app.worker.runner import ExecutionWorker

pytestmark = pytest.mark.integration

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PHP_SAMPLES_DIR = _REPO_ROOT / "samples" / "php"


def _scan_fixture(
    tmp_path: Path, fixture_name: str
) -> tuple[PhpAstScannerResult, CapabilityMap]:
    fixture_dir = _PHP_SAMPLES_DIR / fixture_name
    snapshot_dir = tmp_path / fixture_name
    snapshot_dir.mkdir(parents=True, exist_ok=True)

    included_paths: list[str] = []
    allowed_php_paths: set[str] = set()
    for src in sorted(fixture_dir.rglob("*")):
        if not src.is_file():
            continue
        rel = src.relative_to(fixture_dir).as_posix()
        dest = snapshot_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(src.read_bytes())
        included_paths.append(rel)
        if rel.endswith((".php", ".phtml", ".inc")):
            allowed_php_paths.add(rel)

    repo_id = str(uuid.uuid4())
    composer = inspect_composer_manifest(snapshot_dir, repo_source_id=repo_id)
    config_res = inspect_static_config_files(
        snapshot_dir,
        included_paths=included_paths,
        repo_source_id=repo_id,
    )
    runner = DockerPhpAstRunner(Settings(_env_file=None, repo_parse_timeout_seconds=45.0))
    ast_res = runner.run_scan(
        snapshot_dir=snapshot_dir,
        allowed_relative_paths=allowed_php_paths,
        target_php_version=composer.parser_target_version,
        job_id=uuid.uuid4(),
        attempt=1,
    )
    cap_map = GenericPhpAdapter().build_capability_map(
        repo_source_id=repo_id,
        snapshot_hash="e" * 64,
        total_files_in_archive=len(included_paths),
        excluded_files_count=0,
        ast_result=ast_res,
        composer=composer,
        config_result=config_res,
    )
    return ast_res, cap_map


def test_literal_route_with_closure_has_static_path(tmp_path: Path) -> None:
    tmp_path.chmod(0o755)  # Non-root Docker reads only this synthetic fixture.
    path = "routes.php"
    (tmp_path / path).write_text(
        "<?php\n"
        "use Illuminate\\Support\\Facades\\Route;\n"
        "Route::get('/', function () { return 'home'; });\n"
        "Route::get(getenv('OTHER_ROUTE'), function () { return 'other'; });\n",
        encoding="utf-8",
    )
    result = DockerPhpAstRunner(Settings(_env_file=None)).run_scan(
        snapshot_dir=tmp_path,
        allowed_relative_paths={path},
        target_php_version="8.3",
        job_id=uuid.uuid4(),
        attempt=1,
    )
    repo_id = str(uuid.uuid4())
    cap = GenericPhpAdapter().build_capability_map(
        repo_source_id=repo_id,
        snapshot_hash="e" * 64,
        total_files_in_archive=1,
        excluded_files_count=0,
        ast_result=result,
        composer=inspect_composer_manifest(tmp_path, repo_source_id=repo_id),
        config_result=inspect_static_config_files(
            tmp_path, included_paths=[path], repo_source_id=repo_id
        ),
    )
    assert [(route.path, route.is_dynamic_path) for route in cap.routes if route.path == "/"] == [
        ("/", False)
    ]
    assert [
        finding.line
        for finding in cap.coverage.unresolved_dynamic_constructs
        if finding.kind == "dynamic_route"
    ] == [4]


def test_phase3_3_fixtures_11_through_18_with_real_docker_parser(tmp_path: Path) -> None:
    # 11: False positive decoys
    _, cap_11 = _scan_fixture(tmp_path, "11-false-positive-decoys")
    assert cap_11.routes == []
    assert cap_11.external_http_clients == []
    assert cap_11.persistence_models == []
    assert cap_11.validation_rules == []
    assert cap_11.config_references == []
    stub_ctrl = next(c for c in cap_11.controllers if "StubController" in c.class_fqn)
    assert stub_ctrl.implementation_status == "inferred"
    assert all(
        a.implementation_status == "partially_implemented" for a in cap_11.auth_and_middleware
    )

    # 12: Route groups, map(), aliased FQN, __invoke, multi-cURL, PSR-18, Guzzle base_uri
    _, cap_12 = _scan_fixture(tmp_path, "12-route-groups-and-psr18")
    route_map_12 = {(r.method, r.path): r for r in cap_12.routes}
    assert ("GET", "/api/v1/webhooks") in route_map_12
    assert ("POST", "/api/v1/webhooks") in route_map_12
    assert (
        route_map_12[("POST", "/api/v1/webhooks")].handler_symbol
        == "App\\Http\\PayoutController::handleWebhook"
    )
    assert ("GET", "/api/v2/payouts") in route_map_12
    assert (
        route_map_12[("GET", "/api/v2/payouts")].handler_symbol
        == "App\\Http\\PayoutController::listPayouts"
    )
    assert ("POST", "/api/v2/charges") in route_map_12
    assert (
        route_map_12[("POST", "/api/v2/charges")].handler_symbol
        == "App\\Routing\\ChargeAction::__invoke"
    )

    http_urls_12 = {h.target_url_or_expr for h in cap_12.external_http_clients}
    assert "https://hooks.partner.example/v1/ack" not in http_urls_12
    assert any(
        h.client_library == "psr18" and h.php_method == "sendRequest" and h.is_dynamic_target
        for h in cap_12.external_http_clients
    )
    assert any(
        "cURL handle identity" in item.reason
        for item in cap_12.coverage.unresolved_dynamic_constructs
    )
    assert any(
        h.client_library == "guzzle" and h.target_url_or_expr == "https://api.stripe.com/payouts"
        for h in cap_12.external_http_clients
    )

    # 13: SQL JOINs, bound columns, OOP mysqli dynamic query
    _, cap_13 = _scan_fixture(tmp_path, "13-sql-joins-mysqli-oop-and-columns")
    tables_13 = {p.table_or_collection for p in cap_13.persistence_models}
    assert "orders" in tables_13
    assert "ledger_entries" in tables_13
    assert any(
        rel.relation == "persists" and rel.target_symbol == "table:order_items"
        for rel in cap_13.relationships
    )
    ledger_entry = next(
        p for p in cap_13.persistence_models if p.table_or_collection == "ledger_entries"
    )
    assert {"event_type", "amount_minor"}.issubset(set(ledger_entry.columns_or_fields))
    assert any(
        p.persistence_style == "mysqli" and p.is_dynamic_query for p in cap_13.persistence_models
    )

    # 14: Bracketed multi-namespace, traits, BaseJsonController responses, #[Route], calls edge
    _, cap_14 = _scan_fixture(tmp_path, "14-traits-inheritance-and-namespaces")
    route_map_14 = {(r.method, r.path): r for r in cap_14.routes}
    assert ("POST", "/api/v3/capture") in route_map_14
    cap_route = route_map_14[("POST", "/api/v3/capture")]
    assert cap_route.handler_symbol == "App\\Api\\CaptureController::capture"
    assert "422" in cap_route.response_statuses
    assert any(
        rel.relation == "calls"
        and rel.target_symbol == "App\\Traits\\BillingGatewayInterface::capture"
        for rel in cap_14.relationships
    )

    # 15: Session auth + getallheaders + nested array validation + multi-arg isset
    _, cap_15 = _scan_fixture(tmp_path, "15-session-auth-rbac-and-nested-validation")
    assert any(
        a.kind == "session" and a.implementation_status == "explicitly_implemented"
        for a in cap_15.auth_and_middleware
    )
    all_fields_15 = {k for v in cap_15.validation_rules for k in v.rules_by_field}
    assert {"order_id", "customer.email", "reference"}.issubset(all_fields_15)

    # 16: Dynamic constructs
    _, cap_16 = _scan_fixture(tmp_path, "16-dynamic-and-unresolvable-constructs")
    dyn_kinds_16 = {d.kind for d in cap_16.coverage.unresolved_dynamic_constructs}
    assert {"dynamic_call", "dynamic_instantiation"}.issubset(dyn_kinds_16)

    # 17: PHP interval >=7.1 <7.4 + static config routes.yaml
    _, cap_17 = _scan_fixture(tmp_path, "17-php-version-interval-and-config-files")
    assert cap_17.framework_detection.parser_target_php_version == "7.3"
    assert len(cap_17.coverage.version_mismatch_files) == 1
    assert any(r.path == "/config-health" for r in cap_17.routes)
    assert any(c.config_key == "PARTNER_API_KEY" for c in cap_17.config_references)

    # 18: Secret redaction stress
    ast_18, cap_18 = _scan_fixture(tmp_path, "18-secret-redaction-stress")
    raw_dump = ast_18.model_dump_json() + cap_18.model_dump_json()
    assert "CANARY_" not in raw_dump

    # 19: Nested groups with middleware, closure param tracking, negative $user->get decoy,
    # and scoped base/constructor auth attribution
    _, cap_19 = _scan_fixture(tmp_path, "19-auth-inheritance-and-nested-groups")
    route_map_19 = {(r.method, r.path): r for r in cap_19.routes}
    assert len(route_map_19) == 4
    assert all("/api/v1/<dynamic>" not in path and "role" not in path for _, path in route_map_19)

    charges_route = route_map_19[("POST", "/api/v1/charges")]
    assert charges_route.handler_symbol == "App\\Http\\BillingController::charge"
    assert "Authorization" in charges_route.auth_guards
    assert "AuthTokenMiddleware" in charges_route.middleware

    audit_route = route_map_19[("GET", "/api/v1/admin/audit")]
    assert audit_route.handler_symbol == "App\\Http\\ConstructorGuardController::auditLog"
    assert "X-API-KEY" in audit_route.auth_guards
    assert {"AuthTokenMiddleware", "AuditLogMiddleware"}.issubset(set(audit_route.middleware))

    status_route = route_map_19[("GET", "/status")]
    assert status_route.handler_symbol == "App\\Http\\BillingController::publicStatus"
    assert status_route.auth_guards == []

    hook_route = route_map_19[("POST", "/hooks/inbound")]
    assert "HmacMiddleware" in hook_route.middleware
    assert "HmacMiddleware" in hook_route.auth_guards


def test_worker_and_api_redact_secrets_across_failure_and_audit_channels(tmp_path: Path) -> None:
    """Verify PostgreSQL error_json, audit_events, jobs, and API responses redact runner secrets."""
    settings = get_settings()
    migration_url = settings.test_migration_database_url
    assert "iap_test_db" in migration_url

    backend_dir = _REPO_ROOT / "backend"
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    os.environ["ALEMBIC_DATABASE_URL"] = migration_url
    command.upgrade(cfg, "head")

    truncate_sql = text(
        "TRUNCATE TABLE audit_events, capability_maps, repository_sources, "
        "service_specifications, documentation_sections, documentation_sources, "
        "idempotency_keys, jobs, integration_cases, workspace_members, workspaces, "
        "users CASCADE"
    )
    try:
        with create_db_engine(migration_url).begin() as conn:
            conn.execute(truncate_sql)

        app_engine = create_db_engine(settings.test_database_url, pool_size=6, max_overflow=4)
        session_factory = create_session_factory(app_engine)
        storage_dir = tmp_path / "p33_err_storage"
        test_settings = Settings(
            _env_file=None,
            app_env="test",
            storage_root=storage_dir,
            max_repo_upload_bytes=5_242_880,
            repo_parse_timeout_seconds=30.0,
        )

        with session_factory() as session:
            dev = User(
                email="p33-sec-dev@test.local",
                hashed_password=hash_password("Pass!123"),
                full_name="Phase33 Security Dev",
            )
            session.add(dev)
            session.flush()
            ws = Workspace(name="P33 Sec", slug="p33-sec", owner_id=dev.id)
            session.add(ws)
            session.flush()
            session.add(WorkspaceMember(workspace_id=ws.id, user_id=dev.id, role="developer"))
            case = IntegrationCase(
                workspace_id=ws.id,
                created_by=dev.id,
                title="Redaction Channel Case",
                goal="Verify PostgreSQL and API failure channels redact secret canaries",
            )
            session.add(case)
            session.commit()
            dev_id = dev.id
            ws_id = ws.id
            case_id = case.id

        app = create_app()

        def _override_db() -> Any:
            with session_factory() as s:
                yield s

        app.dependency_overrides[get_db] = _override_db
        app.dependency_overrides[get_settings] = lambda: test_settings
        client = TestClient(app)
        token, _ttl = create_access_token(
            user_id=dev_id,
            email="p33-sec-dev@test.local",
            settings=test_settings,
        )
        headers = {
            "Authorization": f"Bearer {token}",
            "X-Workspace-Id": str(ws_id),
        }

        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("index.php", "<?php echo 'ok';\n")
        resp = client.post(
            f"/api/v1/integrations/{case_id}/repository",
            headers=headers,
            files={"file": ("repo.zip", zip_buf.getvalue(), "application/zip")},
        )
        assert resp.status_code == 201

        trig = client.post(
            f"/api/v1/integrations/{case_id}/analyse-repo",
            headers={**headers, "Idempotency-Key": "p33-sec-trigger"},
            json={"max_attempts": 3},
        )
        assert trig.status_code == 202
        job_id = uuid.UUID(trig.json()["id"])

        class _LeakyFailingRunner(PhpAstRunner):
            def __init__(self, exc: Exception) -> None:
                self._exc = exc

            def run_scan(
                self,
                *,
                snapshot_dir: Path,
                allowed_relative_paths: set[str],
                target_php_version: str,
                job_id: uuid.UUID,
                attempt: int,
                abort_check: Any = None,
            ) -> PhpAstScannerResult:
                raise self._exc

        exceptions_to_check = [
            AstRunnerValidationError(
                "Schema mismatch with Bearer CANARY_DB_VAL_111 and 'api_key' => 'CANARY_DB_VAL_222'"
            ),
            AstOutputLimitExceededError(
                "Output cap hit: hash_hmac('sha256', $b, 'CANARY_DB_LIMIT_333')"
            ),
            AstRunnerTransientError(
                "Container died: new PDO('mysql:h=1', 'u', 'CANARY_DB_TRANS_444')"
            ),
        ]

        # Test permanent failure channels (validation, output limit, exhausted retries)
        for idx, exc in enumerate(exceptions_to_check):
            registry = JobHandlerRegistry()
            registry.register(
                JobType.ANALYSE_REPO.value,
                AnalyseRepoHandler(
                    settings=test_settings,
                    session_factory=session_factory,
                    ast_runner=_LeakyFailingRunner(exc),
                ),
            )
            worker = ExecutionWorker(
                settings=test_settings,
                session_factory=session_factory,
                registry=registry,
                worker_id=f"p33-sec-{idx}",
            )
            with session_factory() as s:
                job_row = s.scalar(select(Job).where(Job.id == job_id))
                assert job_row is not None
                job_row.status = JobStatus.QUEUED.value
                job_row.attempts = 2 if isinstance(exc, AstRunnerTransientError) else 0
                job_row.max_attempts = 3
                job_row.error_json = None
                job_row.lease_owner = None
                job_row.lease_expires_at = None
                s.commit()

            run_summary = worker.run_once()
            assert run_summary["failed_or_requeued"] == 1

        with session_factory() as s:
            repo_row = s.scalar(select(RepositorySource).where(RepositorySource.case_id == case_id))
            job_row = s.scalar(select(Job).where(Job.id == job_id))
            audit_rows = s.scalars(
                select(AuditEvent).where(AuditEvent.case_id == case_id)
            ).all()
            persisted_blob = json.dumps(
                {
                    "repo_err": repo_row.error_json if repo_row else None,
                    "job_err": job_row.error_json if job_row else None,
                    "audits": [a.details_json for a in audit_rows],
                }
            )
            assert "CANARY_DB_" not in persisted_blob

        repo_api = client.get(
            f"/api/v1/integrations/{case_id}/repository",
            headers=headers,
        )
        assert repo_api.status_code == 200
        assert "CANARY_DB_" not in json.dumps(repo_api.json())

        app_engine.dispose()
    finally:
        os.environ.pop("ALEMBIC_DATABASE_URL", None)
        with create_db_engine(migration_url).begin() as conn:
            conn.execute(truncate_sql)
