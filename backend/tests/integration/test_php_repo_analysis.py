"""PostgreSQL, Docker AST container, and ExecutionWorker tests for Milestone 3.2."""

from __future__ import annotations

import io
import json
import os
import subprocess  # noqa: S404
import uuid
import zipfile
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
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
    CapabilityMapRecord,
    IntegrationCase,
    Job,
    RepositorySource,
    ServiceSpecification,
    User,
    Workspace,
    WorkspaceMember,
)
from app.db.session import create_db_engine, create_session_factory, get_db
from app.main import create_app
from app.schemas.capability_map import PhpAstScannerResult
from app.schemas.job import JobStatus, JobType
from app.services.analysis import (
    AstOutputLimitExceededError,
    AstRunnerTransientError,
    DockerPhpAstRunner,
    GenericPhpAdapter,
    PhpAstRunner,
    inspect_composer_manifest,
)
from app.worker.handlers.analyse_repo import AnalyseRepoHandler
from app.worker.registry import JobHandlerRegistry
from app.worker.runner import ExecutionWorker

pytestmark = pytest.mark.integration

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_REPO_ROOT = _BACKEND_DIR.parent
_PHP_SAMPLES_DIR = _REPO_ROOT / "samples" / "php"

_MINI_OPENAPI_YAML = b"""
openapi: 3.0.3
info:
  title: Partner Orders API
  version: "1.0.0"
servers:
  - url: https://api.partner-pay.example/v1
paths:
  /payments:
    post:
      operationId: createPayment
      responses:
        "201":
          description: Created
"""


def _zip_directory_tree(root: Path, *, flatten_sample_prefix: bool = False) -> bytes:
    """Create a deterministic ZIP from files under `root`."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            if flatten_sample_prefix:
                # e.g. 01-plain-php/public/index.php -> s01/public/index.php
                rel = rel
            zf.writestr(rel, path.read_bytes())
    return buf.getvalue()


def _zip_files_dict(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path, data in sorted(files.items()):
            zf.writestr(path, data)
    return buf.getvalue()


@pytest.fixture(scope="module")
def p32_migrated_db_url() -> Generator[str, None, None]:
    """Ensure isolated iap_test_db is upgraded to latest Alembic head."""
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
def p32_engines(p32_migrated_db_url: str) -> Generator[tuple[Engine, Engine], None, None]:
    """Provide runtime (`iap_app`) and cleanup (`iap_migrator`) engines."""
    truncate_sql = text(
        "TRUNCATE TABLE audit_events, capability_maps, repository_sources, "
        "service_specifications, documentation_sections, documentation_sources, "
        "idempotency_keys, jobs, integration_cases, workspace_members, workspaces, "
        "users CASCADE"
    )
    with create_db_engine(get_settings().test_migration_database_url).begin() as conn:
        conn.execute(truncate_sql)
    app_engine = create_db_engine(p32_migrated_db_url, pool_size=12, max_overflow=10)
    migrator_engine = create_db_engine(get_settings().test_migration_database_url)
    try:
        yield app_engine, migrator_engine
    finally:
        app_engine.dispose()
        migrator_engine.dispose()
        with create_db_engine(get_settings().test_migration_database_url).begin() as conn:
            conn.execute(truncate_sql)


@pytest.fixture()
def p32_world(
    p32_engines: tuple[Engine, Engine],
    tmp_path: Path,
) -> dict[str, Any]:
    """Seed developer, viewer, outsider, workspaces, case, FastAPI TestClient & settings."""
    app_engine, _ = p32_engines
    session_factory: sessionmaker[Session] = create_session_factory(app_engine)
    storage_dir = tmp_path / "p32_storage"
    test_settings = Settings(
        _env_file=None,
        app_env="test",
        storage_root=storage_dir,
        max_doc_upload_bytes=1_048_576,
        max_repo_upload_bytes=10_485_760,
        repo_parse_timeout_seconds=45.0,
    )

    with session_factory() as session:
        dev = User(
            email="p32-dev@test.local",
            hashed_password=hash_password("Pass!123"),
            full_name="Phase32 Dev",
        )
        viewer = User(
            email="p32-viewer@test.local",
            hashed_password=hash_password("Pass!123"),
            full_name="Phase32 Viewer",
        )
        outsider = User(
            email="p32-outsider@test.local",
            hashed_password=hash_password("Pass!123"),
            full_name="Phase32 Outsider",
        )
        session.add_all([dev, viewer, outsider])
        session.flush()

        ws_main = Workspace(name="P32 Main", slug="p32-main", owner_id=dev.id)
        ws_other = Workspace(name="P32 Other", slug="p32-other", owner_id=outsider.id)
        session.add_all([ws_main, ws_other])
        session.flush()

        session.add_all(
            [
                WorkspaceMember(workspace_id=ws_main.id, user_id=dev.id, role="developer"),
                WorkspaceMember(workspace_id=ws_main.id, user_id=viewer.id, role="viewer"),
                WorkspaceMember(workspace_id=ws_other.id, user_id=outsider.id, role="admin"),
            ]
        )
        case = IntegrationCase(
            workspace_id=ws_main.id,
            created_by=dev.id,
            title="PHP Target Analysis Case",
            goal="Analyse generic PHP integration repository",
        )
        session.add(case)
        session.commit()
        dev_id, viewer_id, outsider_id = dev.id, viewer.id, outsider.id
        ws_main_id, ws_other_id, case_id = ws_main.id, ws_other.id, case.id

    app = create_app()

    def _override_db() -> Generator[Session, None, None]:
        with session_factory() as s:
            yield s

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: test_settings
    client = TestClient(app)

    def _tok(uid: uuid.UUID, email: str) -> str:
        token, _ttl = create_access_token(
            user_id=uid,
            email=email,
            settings=test_settings,
        )
        return token

    dev_headers = {
        "Authorization": f"Bearer {_tok(dev_id, 'p32-dev@test.local')}",
        "X-Workspace-Id": str(ws_main_id),
    }
    viewer_headers = {
        "Authorization": f"Bearer {_tok(viewer_id, 'p32-viewer@test.local')}",
        "X-Workspace-Id": str(ws_main_id),
    }
    outsider_headers = {
        "Authorization": f"Bearer {_tok(outsider_id, 'p32-outsider@test.local')}",
        "X-Workspace-Id": str(ws_other_id),
    }

    return {
        "client": client,
        "settings": test_settings,
        "session_factory": session_factory,
        "case_id": case_id,
        "dev_id": dev_id,
        "ws_main_id": ws_main_id,
        "dev_headers": dev_headers,
        "viewer_headers": viewer_headers,
        "outsider_headers": outsider_headers,
    }


def test_docker_php_ast_parser_covers_all_10_synthetic_repos_and_blocks_execution(
    tmp_path: Path,
) -> None:
    """Run real pinned Docker AST container over all 10 samples + canary + compat mismatch."""
    snapshot_dir = tmp_path / "combined_php_repo"
    snapshot_dir.mkdir(parents=True)

    allowed_paths: set[str] = set()
    for src_file in sorted(_PHP_SAMPLES_DIR.rglob("*")):
        if not src_file.is_file():
            continue
        rel = src_file.relative_to(_PHP_SAMPLES_DIR).as_posix()
        dest = snapshot_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(src_file.read_bytes())
        if rel.endswith(".php"):
            allowed_paths.add(rel)

    # Canary execution test: valid PHP calling file_put_contents / shell_exec + PHP 8.2 readonly DTO
    canary_rel = "canary/DangerousCanary.php"
    canary_file = snapshot_dir / canary_rel
    canary_file.parent.mkdir(parents=True, exist_ok=True)
    canary_file.write_text(
        "<?php\nfile_put_contents('/tmp/CANARY_WAS_EXECUTED.txt', 'pwned');\n"
        "shell_exec('id');\n"
        "readonly class CompatReadonlyDto { public function __construct(public string $id) {} }\n",
        encoding="utf-8",
    )
    allowed_paths.add(canary_rel)

    # Declare composer.json PHP 7.4 so CompatReadonlyDto exercises target-version mismatch fallback
    (snapshot_dir / "composer.json").write_text(
        json.dumps({"require": {"php": "^7.4"}}),
        encoding="utf-8",
    )

    settings = Settings(_env_file=None, repo_parse_timeout_seconds=45.0)
    runner = DockerPhpAstRunner(settings)
    repo_id = str(uuid.uuid4())

    composer = inspect_composer_manifest(snapshot_dir, repo_source_id=repo_id)
    assert composer.parser_target_version == "7.4"

    ast_result = runner.run_scan(
        snapshot_dir=snapshot_dir,
        allowed_relative_paths=allowed_paths,
        target_php_version=composer.parser_target_version,
        job_id=uuid.uuid4(),
        attempt=1,
    )

    assert ast_result.scanned_files_count == len(allowed_paths)
    assert ast_result.nikic_version == "5.10.0"

    # Canary file must NOT have created anything outside container or inside host tmp
    assert not Path("/tmp/CANARY_WAS_EXECUTED.txt").exists()  # noqa: S108

    cap_map = GenericPhpAdapter().build_capability_map(
        repo_source_id=repo_id,
        snapshot_hash="b" * 64,
        total_files_in_archive=len(allowed_paths) + 1,
        excluded_files_count=0,
        ast_result=ast_result,
        composer=composer,
    )

    # 1. Plain PHP + static routes + dynamic routes
    route_paths = {(r.method, r.path): r for r in cap_map.routes}
    assert ("GET", "/health") in route_paths
    assert ("GET", "/api/v1/orders") in route_paths
    assert ("POST", "/api/v1/orders") in route_paths
    assert ("DELETE", "/api/v1/orders/{id}") in route_paths
    assert any(r.is_dynamic_path and r.implementation_status == "inferred" for r in cap_map.routes)

    # 2. Controller & Service DI relationships
    ctrl_fqns = {c.class_fqn for c in cap_map.controllers}
    svc_fqns = {s.class_fqn for s in cap_map.services}
    assert "App\\Controller\\OrderController" in ctrl_fqns
    assert "App\\Service\\OrderService" in svc_fqns
    assert any(
        rel.source_symbol == "App\\Service\\OrderService"
        and rel.relation == "injects"
        and "PaymentGateway" in rel.target_symbol
        for rel in cap_map.relationships
    )

    # 3. PDO persistence & SQL tables (secret scrubbed!)
    assert any(
        p.persistence_style == "pdo" and p.table_or_collection == "orders"
        for p in cap_map.persistence_models
    )

    # 4. cURL remains visible until options and execution are linked to one handle.
    assert any(
        item.file_path.endswith("PartnerApiClient.php") and "cURL handle identity" in item.reason
        for item in cap_map.coverage.unresolved_dynamic_constructs
    )
    assert all(h.client_library != "curl" for h in cap_map.external_http_clients)

    # 5. Auth checks & HMAC
    auth_kinds = {a.kind for a in cap_map.auth_and_middleware}
    assert "bearer" in auth_kinds
    assert "hmac" in auth_kinds

    # 6. Validation rules
    assert any(
        "customer_id" in v.rules_by_field
        and "amount_cents" in v.rules_by_field
        and "email" in v.rules_by_field
        for v in cap_map.validation_rules
    )

    # 7. JSON responses & exceptions
    assert any(
        "200" in r.status_codes
        and "400" in r.status_codes
        and "InvalidArgumentException" in r.exception_classes
        for r in cap_map.responses_and_errors
    )

    # 8. Config references (key names preserved)
    cfg_keys = {c.config_key for c in cap_map.config_references}
    assert {
        "APP_SERVICE_NAME",
        "PAYMENT_GATEWAY_URL",
        "APP_ENV",
        "WEBHOOK_SIGNING_SECRET",
    } <= cfg_keys

    # 9. Invalid syntax captured without aborting healthy.php
    assert len(cap_map.coverage.syntax_error_files) == 1
    assert cap_map.coverage.syntax_error_files[0].file_path.endswith("broken.php")
    assert any("StatusReporter" in svc.class_fqn for svc in cap_map.services)

    # 10. PHP 7.4 -> 8.2 compatibility mismatch detected cleanly
    assert any(
        "DangerousCanary.php" in rec.file_path for rec in cap_map.coverage.version_mismatch_files
    )

    # 11. Secret redaction verification across full serialized CapabilityMap
    serialized = cap_map.model_dump_json()
    assert "super_secret_db_password_value" not in serialized
    assert "sk_test_51FAKE999EXAMPLE000" not in serialized


def test_configured_outbound_url_survives_validation_guards(tmp_path: Path) -> None:
    tmp_path.chmod(0o755)  # Non-root Docker reads only this synthetic fixture.
    path = "InventoryClient.php"
    (tmp_path / path).write_text(r"""<?php
use Illuminate\Support\Facades\Http;
final class InventoryClient {
    public function send(string $reference, array $items) {
        if (trim($reference) === '' || $items === []) {
            throw new \InvalidArgumentException('Invalid payload');
        }
        foreach ($items as $item) {
            if (!is_int($item['quantity'] ?? null)) {
                throw new \InvalidArgumentException('Invalid quantity');
            }
        }
        $url = rtrim((string) config('services.provider.url'), '/');
        return Http::withHeaders(['X-Store-ID' => config('services.provider.store_id')])
            ->post($url.'/v1/orders', ['reference' => $reference, 'items' => $items]);
    }
    public function conditional(bool $configured, string $other) {
        $url = $other;
        if ($configured) {
            $url = (string) config('services.provider.url');
        }
        return Http::withHeaders(['X-Store-ID' => 'example'])->post($url.'/v1/orders');
    }
    public function overwritten(string $other) {
        $url = (string) config('services.provider.url');
        $url = $other;
        return Http::withHeaders(['X-Store-ID' => 'example'])->post($url.'/v1/orders');
    }
}
""", encoding="utf-8")
    ast = DockerPhpAstRunner(Settings(_env_file=None)).run_scan(
        snapshot_dir=tmp_path, allowed_relative_paths={path}, target_php_version="8.3",
        job_id=uuid.uuid4(), attempt=1,
    )
    cap = GenericPhpAdapter().build_capability_map(
        repo_source_id=str(uuid.uuid4()), snapshot_hash="0" * 64, total_files_in_archive=1,
        excluded_files_count=0, ast_result=ast,
        composer=inspect_composer_manifest(tmp_path, repo_source_id=str(uuid.uuid4())),
    )
    requests = {call.caller_symbol: call for call in cap.external_http_clients}
    guarded = requests["InventoryClient::send"]
    assert guarded.target_config_key == "services.provider.url"
    assert guarded.target_url_or_expr == "{dyn}/v1/orders"
    assert guarded.is_dynamic_target
    assert "X-Store-ID" in guarded.auth_header_hints
    assert requests["InventoryClient::conditional"].target_config_key is None
    assert requests["InventoryClient::overwritten"].target_config_key is None


def test_docker_container_timeout_kills_and_cleans_up_container(tmp_path: Path) -> None:
    """Timeout in DockerPhpAstRunner kills active container and leaves zero leftover containers."""
    tmp_path.chmod(0o755)  # Non-root Docker reads only this synthetic fixture.
    settings = Settings(_env_file=None, repo_parse_timeout_seconds=1.0)
    runner = DockerPhpAstRunner(settings)
    captured: dict[str, str] = {}

    def _slow_cmd(container_name: str, **_kwargs: Any) -> list[str]:
        captured["name"] = container_name
        return [
            "docker",
            "run",
            "--rm",
            "--name",
            container_name,
            "--network=none",
            "--read-only",
            "--user",
            "65532:65532",
            "--cap-drop=ALL",
            "--entrypoint",
            "php",
            settings.php_ast_image,
            "-r",
            "sleep(15);",
        ]

    runner.build_docker_command = _slow_cmd  # type: ignore[method-assign]
    with pytest.raises(AstRunnerTransientError, match="timed out"):
        runner.run_scan(
            snapshot_dir=tmp_path,
            allowed_relative_paths=set(),
            target_php_version="8.3",
            job_id=uuid.uuid4(),
            attempt=1,
        )

    ps = subprocess.run(  # noqa: S603
        [  # noqa: S607
            "docker",
            "ps",
            "-a",
            "--filter",
            f"name={captured['name']}",
            "--format",
            "{{.Names}}",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert ps.stdout.strip() == ""


def test_docs_first_and_repo_first_pipelines_reconcile_readiness_and_rbac(
    p32_world: dict[str, Any],
) -> None:
    """Both docs-first and repo-first sequences reach repo_analysed only with both artifacts."""
    client: TestClient = p32_world["client"]
    settings: Settings = p32_world["settings"]
    session_factory: sessionmaker[Session] = p32_world["session_factory"]
    dev_id: uuid.UUID = p32_world["dev_id"]
    ws_main_id: uuid.UUID = p32_world["ws_main_id"]
    dev_headers: dict[str, str] = p32_world["dev_headers"]
    viewer_headers: dict[str, str] = p32_world["viewer_headers"]
    outsider_headers: dict[str, str] = p32_world["outsider_headers"]

    # Case A: Docs first -> Repository second (via full HTTP API + ExecutionWorker + real Docker)
    case_a_id = uuid.UUID(str(p32_world["case_id"]))

    # Validation checks on /analyse-repo before uploading repository
    assert (
        client.post(
            f"/api/v1/integrations/{case_a_id}/analyse-repo", headers=dev_headers
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_a_id}/analyse-repo",
            headers={**viewer_headers, "Idempotency-Key": "viewer-blocked"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_a_id}/analyse-repo",
            headers={**outsider_headers, "Idempotency-Key": "outsider-404"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_a_id}/analyse-repo",
            headers={**dev_headers, "Idempotency-Key": "no-repo-yet"},
        ).status_code
        == 422
    )

    # 1. Docs first
    doc_up = client.post(
        f"/api/v1/integrations/{case_a_id}/documentation",
        headers=dev_headers,
        files={"file": ("openapi.yaml", _MINI_OPENAPI_YAML, "application/yaml")},
    )
    assert doc_up.status_code == 201
    doc_job = client.post(
        f"/api/v1/integrations/{case_a_id}/analyse-docs",
        headers={**dev_headers, "Idempotency-Key": "case-a-docs"},
    )
    assert doc_job.status_code == 202

    worker = ExecutionWorker(settings=settings, session_factory=session_factory)
    worker.run_once()

    with session_factory() as s:
        case_a = s.execute(
            select(IntegrationCase).where(IntegrationCase.id == case_a_id)
        ).scalar_one()
        assert case_a.status == "spec_ready"

    # 2. Upload PHP ZIP (PDO + cURL + Auth) & analyse-repo independently
    repo_zip = _zip_directory_tree(_PHP_SAMPLES_DIR / "05-curl-external-api")
    repo_up = client.post(
        f"/api/v1/integrations/{case_a_id}/repository",
        headers=dev_headers,
        files={"file": ("partner-client.zip", repo_zip, "application/zip")},
    )
    assert repo_up.status_code == 201

    trig1 = client.post(
        f"/api/v1/integrations/{case_a_id}/analyse-repo",
        headers={**dev_headers, "Idempotency-Key": "case-a-repo"},
    )
    assert trig1.status_code == 202
    assert trig1.headers["X-Idempotency-Replayed"] == "false"

    trig_replay = client.post(
        f"/api/v1/integrations/{case_a_id}/analyse-repo",
        headers={**dev_headers, "Idempotency-Key": "case-a-repo"},
    )
    assert trig_replay.status_code == 202
    assert trig_replay.headers["X-Idempotency-Replayed"] == "true"
    assert trig_replay.json()["id"] == trig1.json()["id"]

    worker.run_once()

    with session_factory() as s:
        case_a = s.execute(
            select(IntegrationCase).where(IntegrationCase.id == case_a_id)
        ).scalar_one()
        assert case_a.status == "repo_analysed"
        assert case_a.current_stage == 4
        repo_row = s.execute(
            select(RepositorySource).where(RepositorySource.case_id == case_a_id)
        ).scalar_one()
        assert repo_row.analysis_status == "analysed"

    cap_get = client.get(
        f"/api/v1/integrations/{case_a_id}/capability-map",
        headers=viewer_headers,
    )
    assert cap_get.status_code == 200
    body = cap_get.json()
    assert body["version"] == 1
    assert body["primary_framework"] == "generic_php"
    assert "sk_test_51FAKE999EXAMPLE000" not in json.dumps(body)
    assert (
        client.get(
            f"/api/v1/integrations/{case_a_id}/capability-map",
            headers=outsider_headers,
        ).status_code
        == 404
    )

    # Case B: Repository FIRST on fresh `intake` case -> Documentation SECOND
    with session_factory() as s:
        case_b = IntegrationCase(
            workspace_id=ws_main_id,
            created_by=dev_id,
            title="Repo-First Sequence B",
            goal="Verify repo analysis succeeds before docs exist",
        )
        s.add(case_b)
        s.commit()
        case_b_id = case_b.id

    repo_b_zip = _zip_directory_tree(_PHP_SAMPLES_DIR / "04-pdo-persistence")
    assert (
        client.post(
            f"/api/v1/integrations/{case_b_id}/repository",
            headers=dev_headers,
            files={"file": ("pdo-repo.zip", repo_b_zip, "application/zip")},
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_b_id}/analyse-repo",
            headers={**dev_headers, "Idempotency-Key": "case-b-repo"},
        ).status_code
        == 202
    )
    worker.run_once()

    with session_factory() as s:
        case_b = s.execute(
            select(IntegrationCase).where(IntegrationCase.id == case_b_id)
        ).scalar_one()
        # MUST NOT become repo_analysed before ServiceSpecification exists!
        assert case_b.status == "intake"
        cap_b = s.execute(
            select(CapabilityMapRecord).where(CapabilityMapRecord.case_id == case_b_id)
        ).scalar_one_or_none()
        assert cap_b is not None
        assert "super_secret_db_password_value" not in json.dumps(cap_b.map_json)

    # Upload + analyse docs on Case B -> shared reconciler moves spec_ready -> repo_analysed
    assert (
        client.post(
            f"/api/v1/integrations/{case_b_id}/documentation",
            headers=dev_headers,
            files={"file": ("openapi.yaml", _MINI_OPENAPI_YAML, "application/yaml")},
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/integrations/{case_b_id}/analyse-docs",
            headers={**dev_headers, "Idempotency-Key": "case-b-docs"},
        ).status_code
        == 202
    )
    worker.run_once()

    with session_factory() as s:
        case_b = s.execute(
            select(IntegrationCase).where(IntegrationCase.id == case_b_id)
        ).scalar_one()
        assert case_b.status == "repo_analysed"
        assert case_b.current_stage == 4
        spec_b = s.execute(
            select(ServiceSpecification).where(ServiceSpecification.case_id == case_b_id)
        ).scalar_one_or_none()
        assert spec_b is not None
        events = list(
            s.execute(
                select(AuditEvent.event_type)
                .where(AuditEvent.case_id == case_b_id)
                .order_by(AuditEvent.created_at.asc())
            ).scalars()
        )
        assert "repo.analysed" in events
        assert "capability_map.generated" in events
        assert "spec.generated" in events
        assert events.count("case.state_transitioned") == 3


def test_concurrent_doc_and_repo_workers_and_retry_failure_modes(
    p32_world: dict[str, Any],
) -> None:
    """Concurrent docs+repo analysis serializes safely; transient retries vs permanent cap fail."""
    client: TestClient = p32_world["client"]
    settings: Settings = p32_world["settings"]
    session_factory: sessionmaker[Session] = p32_world["session_factory"]
    dev_id: uuid.UUID = p32_world["dev_id"]
    ws_main_id: uuid.UUID = p32_world["ws_main_id"]
    dev_headers: dict[str, str] = p32_world["dev_headers"]

    # 1. Concurrent docs + repo workers on a fresh case
    with session_factory() as s:
        race_case = IntegrationCase(
            workspace_id=ws_main_id,
            created_by=dev_id,
            title="Concurrent Readiness Case",
            goal="Verify row-locked readiness reconciliation under parallel workers",
        )
        s.add(race_case)
        s.commit()
        race_case_id = race_case.id

    assert (
        client.post(
            f"/api/v1/integrations/{race_case_id}/documentation",
            headers=dev_headers,
            files={"file": ("openapi.yaml", _MINI_OPENAPI_YAML, "application/yaml")},
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/integrations/{race_case_id}/repository",
            headers=dev_headers,
            files={
                "file": (
                    "plain.zip",
                    _zip_directory_tree(_PHP_SAMPLES_DIR / "01-plain-php"),
                    "application/zip",
                )
            },
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/integrations/{race_case_id}/analyse-docs",
            headers={**dev_headers, "Idempotency-Key": "race-docs"},
        ).status_code
        == 202
    )
    assert (
        client.post(
            f"/api/v1/integrations/{race_case_id}/analyse-repo",
            headers={**dev_headers, "Idempotency-Key": "race-repo"},
        ).status_code
        == 202
    )

    def _run_worker(idx: int) -> None:
        w = ExecutionWorker(
            settings=settings,
            session_factory=session_factory,
            worker_id=f"race-worker-{idx}",
        )
        w.run_once()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_run_worker, 1)
        f2 = pool.submit(_run_worker, 2)
        f1.result()
        f2.result()

    with session_factory() as s:
        race_case = s.execute(
            select(IntegrationCase).where(IntegrationCase.id == race_case_id)
        ).scalar_one()
        assert race_case.status == "repo_analysed"
        assert race_case.current_stage == 4
        transitions = list(
            s.execute(
                select(AuditEvent)
                .where(
                    AuditEvent.case_id == race_case_id,
                    AuditEvent.event_type == "case.state_transitioned",
                )
                .order_by(AuditEvent.created_at.asc())
            ).scalars()
        )
        assert [e.details_json["to_status"] for e in transitions] == [
            "docs_ingested",
            "spec_ready",
            "repo_analysed",
        ]

    # Re-enqueue and run analyse-repo again: retry stays idempotent (no duplicate transition)
    re_job = client.post(
        f"/api/v1/integrations/{race_case_id}/analyse-repo",
        headers={**dev_headers, "Idempotency-Key": "race-repo-v2"},
    )
    assert re_job.status_code == 202
    ExecutionWorker(settings=settings, session_factory=session_factory).run_once()
    with session_factory() as s:
        transitions_after = list(
            s.execute(
                select(AuditEvent).where(
                    AuditEvent.case_id == race_case_id,
                    AuditEvent.event_type == "case.state_transitioned",
                )
            ).scalars()
        )
        assert len(transitions_after) == 3

    # 2. Retry on transient error then permanent failure on output-limit violation
    class _FlakyThenOverflowRunner(PhpAstRunner):
        def __init__(self) -> None:
            self.calls = 0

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
            self.calls += 1
            if self.calls == 1:
                raise AstRunnerTransientError("Temporary Docker daemon hiccup")
            raise AstOutputLimitExceededError("PHP AST parser stdout exceeded limit")

    with session_factory() as s:
        err_case = IntegrationCase(
            workspace_id=ws_main_id,
            created_by=dev_id,
            title="Retry and Limit Failure Case",
            goal="Test transient retry vs permanent output limit failure",
        )
        s.add(err_case)
        s.commit()
        err_case_id = err_case.id

    mini_zip = _zip_files_dict({"index.php": b"<?php echo 'hi';\n"})
    assert (
        client.post(
            f"/api/v1/integrations/{err_case_id}/repository",
            headers=dev_headers,
            files={"file": ("mini.zip", mini_zip, "application/zip")},
        ).status_code
        == 201
    )
    job_resp = client.post(
        f"/api/v1/integrations/{err_case_id}/analyse-repo",
        headers={**dev_headers, "Idempotency-Key": "err-repo-run"},
        json={"max_attempts": 3},
    )
    assert job_resp.status_code == 202
    job_id = uuid.UUID(job_resp.json()["id"])

    custom_registry = JobHandlerRegistry()
    custom_registry.register(
        JobType.ANALYSE_REPO.value,
        AnalyseRepoHandler(
            settings=settings,
            session_factory=session_factory,
            ast_runner=_FlakyThenOverflowRunner(),
        ),
    )
    single_job_settings = settings.model_copy(update={"worker_max_jobs_per_cycle": 1})
    flaky_worker = ExecutionWorker(
        settings=single_job_settings,
        session_factory=session_factory,
        registry=custom_registry,
    )
    # Cycle 1 -> TransientJobError -> requeued (attempts=1)
    res1 = flaky_worker.run_once()
    assert res1["failed_or_requeued"] == 1
    with session_factory() as s:
        j = s.execute(select(Job).where(Job.id == job_id)).scalar_one()
        assert j.status == JobStatus.QUEUED.value
        assert j.attempts == 1

    # Cycle 2 -> AstOutputLimitExceededError -> PermanentJobError (failed permanently at attempts=2)
    res2 = flaky_worker.run_once()
    assert res2["failed_or_requeued"] == 1
    with session_factory() as s:
        j = s.execute(select(Job).where(Job.id == job_id)).scalar_one()
        assert j.status == JobStatus.FAILED.value
        assert j.attempts == 2
        assert "exceeded limit" in str(j.error_json)
        repo_row = s.execute(
            select(RepositorySource).where(RepositorySource.case_id == err_case_id)
        ).scalar_one()
        assert repo_row.analysis_status == "failed"
