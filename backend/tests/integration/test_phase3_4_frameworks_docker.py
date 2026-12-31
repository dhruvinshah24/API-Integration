"""Docker AST + ExecutionWorker + PostgreSQL integration tests for Phase 3.4 adapters."""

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
    CapabilityMapRecord,
    IntegrationCase,
    RepositorySource,
    User,
    Workspace,
    WorkspaceMember,
)
from app.db.session import create_db_engine, create_session_factory, get_db
from app.main import create_app
from app.schemas.capability_map import CapabilityMap, PhpAstScannerResult
from app.services.analysis import (
    DockerPhpAstRunner,
    inspect_composer_manifest,
    inspect_static_config_files,
    select_framework_adapter,
)
from app.worker.runner import ExecutionWorker

pytestmark = pytest.mark.integration

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PHP_SAMPLES_DIR = _REPO_ROOT / "samples" / "php"


def _scan_with_selected_adapter(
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
    adapter = select_framework_adapter(
        ast_result=ast_res,
        composer=composer,
        config_result=config_res,
    )
    cap_map = adapter.build_capability_map(
        repo_source_id=repo_id,
        snapshot_hash="a" * 64,
        total_files_in_archive=len(included_paths),
        excluded_files_count=0,
        ast_result=ast_res,
        composer=composer,
        config_result=config_res,
    )
    return ast_res, cap_map


def test_phase3_4_laravel_symfony_and_generic_fallback_with_docker(tmp_path: Path) -> None:
    # 1. Laravel 20 fixture -> auto-selects LaravelAdapter
    ast_20, cap_20 = _scan_with_selected_adapter(tmp_path, "20-laravel-api-integration")
    assert cap_20.framework_detection.primary_framework == "laravel"
    assert "CANARY_" not in (ast_20.model_dump_json() + cap_20.model_dump_json())

    r20 = {(r.method, r.path): r for r in cap_20.routes}
    assert ("GET", "/v1/orders") in r20
    assert ("POST", "/v1/orders") in r20
    assert ("DELETE", "/v1/orders/{order}") in r20
    assert ("POST", "/v1/webhooks/stripe") in r20
    assert ("GET", "/audit/logs") in r20
    assert ("GET", "/ping") in r20 and ("POST", "/ping") in r20

    # FormRequest rules propagate to POST /v1/orders; only(['destroy']) scopes can:manage-orders
    post_orders = r20[("POST", "/v1/orders")]
    assert post_orders.handler_symbol == "App\\Http\\Controllers\\OrderController::store"
    assert {"customer_id", "amount_cents", "currency"}.issubset(set(post_orders.request_params))
    assert "auth:sanctum" in post_orders.auth_guards
    assert not any("can:manage-orders" in g for g in r20[("GET", "/v1/orders")].auth_guards)
    assert any("can:manage-orders" in g for g in r20[("DELETE", "/v1/orders/{order}")].auth_guards)
    assert r20[("GET", "/audit/logs")].handler_symbol == (
        "App\\Http\\Controllers\\AuditController::index"
    )

    # Eloquent Order + empty decoy model
    order_model = next(p for p in cap_20.persistence_models if p.entity_name == "Order")
    assert order_model.persistence_style == "eloquent"
    assert order_model.table_or_collection == "orders"
    assert {"customer_id", "amount_cents", "currency"}.issubset(set(order_model.columns_or_fields))
    assert "CANARY_LARAVEL_HIDDEN_MODEL_KEY" not in order_model.columns_or_fields
    decoy_model = next(p for p in cap_20.persistence_models if p.entity_name == "EmptyDecoyModel")
    assert decoy_model.implementation_status == "partially_implemented"

    # Laravel Http:: calls & ServiceProvider binding
    assert any(
        h.client_library == "laravel_http"
        and h.target_url_or_expr == "https://api.stripe.com/v1/charges"
        and "Authorization" in h.auth_header_hints
        for h in cap_20.external_http_clients
    )
    assert any(
        h.client_library == "laravel_http" and h.is_dynamic_target
        for h in cap_20.external_http_clients
    )
    assert any(
        rel.relation == "injects"
        and "BillingGatewayInterface" in rel.source_symbol
        and "StripeBillingGateway" in rel.target_symbol
        for rel in cap_20.relationships
    )
    assert {c.config_key for c in cap_20.config_references}.issuperset(
        {"services.audit.endpoint", "AUDIT_ENABLED"}
    )

    # 2. Symfony 21 fixture -> auto-selects SymfonyAdapter
    ast_21, cap_21 = _scan_with_selected_adapter(tmp_path, "21-symfony-api-integration")
    assert cap_21.framework_detection.primary_framework == "symfony"
    assert "CANARY_" not in (ast_21.model_dump_json() + cap_21.model_dump_json())
    assert any("malformed YAML" in w for w in cap_21.analysis_warnings)

    r21 = {(r.method, r.path): r for r in cap_21.routes}
    # Duplicate YAML /api/invoices + attribute /api/invoices deduplicated into 1 route
    assert len([r for r in cap_21.routes if r.method == "POST" and r.path == "/api/invoices"]) == 1
    assert ("POST", "/api/webhooks/bank") in r21
    assert r21[("POST", "/api/webhooks/bank")].handler_symbol == (
        "App\\Controller\\WebhookInvokeController::__invoke"
    )
    inv_create = r21[("POST", "/api/invoices")]
    assert {"customerEmail", "amountCents"}.issubset(set(inv_create.request_params))
    assert {"201", "422"}.issubset(set(inv_create.response_statuses))
    assert "ROLE_SUPER_ADMIN" in r21[("GET", "/api/admin/export")].auth_guards
    assert "ROLE_ADMIN" in r21[("GET", "/api/admin/export")].auth_guards
    assert r21[("GET", "/health")].auth_guards == []

    inv_entity = next(p for p in cap_21.persistence_models if p.entity_name == "Invoice")
    assert inv_entity.persistence_style == "doctrine"
    assert inv_entity.table_or_collection == "invoices"
    assert {"id", "invoiceNo"}.issubset(set(inv_entity.columns_or_fields))
    assert any(
        h.client_library == "symfony_http_client"
        and h.target_url_or_expr == "https://api.bank.example/v2/settle"
        and "Authorization" in h.auth_header_hints
        for h in cap_21.external_http_clients
    )
    assert any(
        rel.relation == "injects"
        and rel.source_symbol == "App\\Contract\\SettlementInterface"
        and rel.target_symbol == "App\\Service\\BankSettlementService"
        for rel in cap_21.relationships
    )

    # 3. Decoy 22 fixture -> stays generic_php (NOT Symfony or Laravel)
    _, cap_22 = _scan_with_selected_adapter(tmp_path, "22-framework-decoys-and-generic-fallback")
    assert cap_22.framework_detection.primary_framework == "generic_php"
    assert not any(
        p.persistence_style in {"eloquent", "doctrine"} for p in cap_22.persistence_models
    )


def test_worker_end_to_end_auto_selects_laravel_and_symfony_adapters(tmp_path: Path) -> None:
    """Upload zipped Laravel & Symfony fixtures to API, run ExecutionWorker, verify API & DB."""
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
        test_settings = Settings(
            _env_file=None,
            app_env="test",
            storage_root=tmp_path / "p34_storage",
            max_repo_upload_bytes=10_485_760,
            repo_parse_timeout_seconds=45.0,
        )

        with session_factory() as s:
            dev = User(
                email="p34-dev@test.local",
                hashed_password=hash_password("Pass!123"),
                full_name="Phase34 Dev",
            )
            s.add(dev)
            s.flush()
            ws = Workspace(name="P34 WS", slug="p34-ws", owner_id=dev.id)
            s.add(ws)
            s.flush()
            s.add(WorkspaceMember(workspace_id=ws.id, user_id=dev.id, role="developer"))
            c_lar = IntegrationCase(
                workspace_id=ws.id,
                created_by=dev.id,
                title="Laravel E2E Case",
                goal="Analyse Laravel ZIP",
            )
            c_sym = IntegrationCase(
                workspace_id=ws.id,
                created_by=dev.id,
                title="Symfony E2E Case",
                goal="Analyse Symfony ZIP",
            )
            s.add_all([c_lar, c_sym])
            s.commit()
            dev_id, ws_id, c_lar_id, c_sym_id = dev.id, ws.id, c_lar.id, c_sym.id

        app = create_app()

        def _override_db() -> Any:
            with session_factory() as s:
                yield s

        app.dependency_overrides[get_db] = _override_db
        app.dependency_overrides[get_settings] = lambda: test_settings
        client = TestClient(app)
        token, _ = create_access_token(
            user_id=dev_id,
            email="p34-dev@test.local",
            settings=test_settings,
        )
        headers = {"Authorization": f"Bearer {token}", "X-Workspace-Id": str(ws_id)}

        def _zip_fixture(folder: str) -> bytes:
            buf = io.BytesIO()
            root = _PHP_SAMPLES_DIR / folder
            with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
                for p in sorted(root.rglob("*")):
                    if p.is_file():
                        zf.writestr(p.relative_to(root).as_posix(), p.read_bytes())
            return buf.getvalue()

        for cid, folder, key in (
            (c_lar_id, "20-laravel-api-integration", "p34-lar"),
            (c_sym_id, "21-symfony-api-integration", "p34-sym"),
        ):
            assert (
                client.post(
                    f"/api/v1/integrations/{cid}/repository",
                    headers=headers,
                    files={"file": (f"{folder}.zip", _zip_fixture(folder), "application/zip")},
                ).status_code
                == 201
            )
            assert (
                client.post(
                    f"/api/v1/integrations/{cid}/analyse-repo",
                    headers={**headers, "Idempotency-Key": key},
                ).status_code
                == 202
            )

        worker = ExecutionWorker(settings=test_settings, session_factory=session_factory)
        assert worker.run_once()["succeeded"] == 2

        lar_resp = client.get(f"/api/v1/integrations/{c_lar_id}/capability-map", headers=headers)
        sym_resp = client.get(f"/api/v1/integrations/{c_sym_id}/capability-map", headers=headers)
        assert lar_resp.status_code == 200 and sym_resp.status_code == 200
        assert lar_resp.json()["primary_framework"] == "laravel"
        assert sym_resp.json()["primary_framework"] == "symfony"
        assert "CANARY_" not in (json.dumps(lar_resp.json()) + json.dumps(sym_resp.json()))

        with session_factory() as s:
            maps = s.scalars(select(CapabilityMapRecord)).all()
            assert {m.primary_framework for m in maps} == {"laravel", "symfony"}
            repos = s.scalars(select(RepositorySource)).all()
            assert all(r.analysis_status == "analysed" for r in repos)
            audits = s.scalars(select(AuditEvent)).all()
            assert len(audits) >= 6

        app_engine.dispose()
    finally:
        os.environ.pop("ALEMBIC_DATABASE_URL", None)
        with create_db_engine(migration_url).begin() as conn:
            conn.execute(truncate_sql)


def test_docker_php_parser_preserves_basic_auth_prose_while_redacting_credentials(
    tmp_path: Path,
) -> None:
    """PHP AST container preserves `'Basic auth'` prose while redacting encoded credentials."""
    from app.core.config import get_settings
    from app.services.analysis.ast_runner import DockerPhpAstRunner

    snap = tmp_path / "repo_snap"
    snap.mkdir()
    (snap / "src.php").write_text(
        "<?php\n"
        "$label = str_contains($h, 'Basic auth') ? 'basic' : 'other';\n"
        "$ch = curl_init('https://api.example.test/v1/charges');\n"
        "curl_setopt($ch, CURLOPT_HTTPHEADER, ['Authorization: Basic dXNlcjpwYXNzMTIzNA==']);\n",
        encoding="utf-8",
    )
    runner = DockerPhpAstRunner(settings=get_settings())
    result = runner.run_scan(
        snapshot_dir=snap,
        allowed_relative_paths={"src.php"},
        target_php_version="8.3",
        job_id=uuid.uuid4(),
        attempt=1,
    )
    serialized = result.model_dump_json()
    assert "Basic auth" in serialized
    assert "dXNlcjpwYXNzMTIzNA==" not in serialized
    assert "[REDACTED]" in serialized

