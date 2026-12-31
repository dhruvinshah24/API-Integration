"""Unit tests for Phase 3.3 PHP analysis quality, config inspector, redaction, and symbol table."""

from __future__ import annotations

import io
import json
import logging
import uuid
from pathlib import Path

import pytest

from app.core.config import Settings
from app.core.logging import JsonLogFormatter, SecretRedactionFilter, redact_string
from app.schemas.capability_map import PhpAstScannerResult
from app.services.analysis import (
    AstOutputLimitExceededError,
    AstRunnerTransientError,
    AstRunnerValidationError,
    ComposerInspectionResult,
    DockerPhpAstRunner,
    GenericPhpAdapter,
    inspect_composer_manifest,
    inspect_static_config_files,
    redact_php_evidence,
    validate_ast_scanner_payload,
)
from app.services.analysis.ast_runner import BoundedProcessResult


def test_composer_inspector_handles_intervals_hyphen_upper_bounds_and_dot_php_version(
    tmp_path: Path,
) -> None:
    repo_id = str(uuid.uuid4())

    (tmp_path / "composer.json").write_text(
        json.dumps({"require": {"php": ">=8.0 <8.3"}}),
        encoding="utf-8",
    )
    interval = inspect_composer_manifest(tmp_path, repo_source_id=repo_id)
    assert interval.resolution_status == "range_resolved"
    assert interval.parser_target_version == "8.2"

    (tmp_path / "composer.json").write_text(
        json.dumps({"require": {"php": "8.0 - 8.1"}}),
        encoding="utf-8",
    )
    hyphen = inspect_composer_manifest(tmp_path, repo_source_id=repo_id)
    assert hyphen.resolution_status == "range_resolved"
    assert hyphen.parser_target_version == "8.1"

    (tmp_path / "composer.json").write_text(
        json.dumps({"require": {"php": "<8.2"}}),
        encoding="utf-8",
    )
    upper_only = inspect_composer_manifest(tmp_path, repo_source_id=repo_id)
    assert upper_only.resolution_status == "range_resolved"
    assert upper_only.parser_target_version == "8.1"

    (tmp_path / "composer.json").unlink()
    (tmp_path / ".php-version").write_text("8.2.15\n", encoding="utf-8")
    dot_ver = inspect_composer_manifest(tmp_path, repo_source_id=repo_id)
    assert dot_ver.resolution_status == "exact"
    assert dot_ver.parser_target_version == "8.2"


def test_config_inspector_extracts_yaml_routes_env_and_blocks_xxe(tmp_path: Path) -> None:
    repo_id = str(uuid.uuid4())
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "app.yaml").write_text(
        "service:\n"
        "  base_url: https://api.example.com\n"
        "  secret_token: super_secret_never_emit\n"
        "  api_key: '%env(BILLING_API_KEY)%'\n"
        "routes:\n"
        "  ping:\n"
        "    path: /ping\n"
        "    methods: [GET]\n"
        "    controller: App\\HealthController::ping\n",
        encoding="utf-8",
    )
    (tmp_path / "config" / "bad.xml").write_text(
        '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        '<routes><route path="/x"/></routes>',
        encoding="utf-8",
    )
    (tmp_path / ".htaccess").write_text("AuthType Basic\nRequire valid-user\n", encoding="utf-8")

    res = inspect_static_config_files(
        tmp_path,
        included_paths=["config/app.yaml", "config/bad.xml", ".htaccess"],
        repo_source_id=repo_id,
    )

    assert any(r.path == "/ping" and r.method == "GET" for r in res.routes)
    assert any(
        c.config_key == "BILLING_API_KEY" and c.access_pattern == "env()" for c in res.config_refs
    )
    assert any(a.kind == "basic" and ".htaccess" in a.name for a in res.auth_items)
    assert any("DOCTYPE/ENTITY" in w for w in res.warnings)
    joined_excerpts = " ".join(c.evidence[0].excerpt or "" for c in res.config_refs)
    assert "super_secret_never_emit" not in joined_excerpts


def test_redact_php_evidence_masks_hmac_mysqli_userpwd_and_inline_headers() -> None:
    samples = [
        "hash_hmac('sha256', $body, 'canary_hmac_secret_999')",
        "mysqli_connect($h, $u, 'canary_mysqli_pwd_111', 'db')",
        "curl_setopt($ch, CURLOPT_USERPWD, 'svc:canary_curl_pwd_222')",
        "'X-API-Key: canary_header_key_333'",
        "'X-Auth-Token: canary_auth_tok_444'",
    ]
    for raw in samples:
        masked = redact_php_evidence(raw)
        assert masked is not None
        assert "canary_" not in masked


def test_generic_adapter_suppresses_decoy_routes_http_db_validation_and_stub_promotions() -> None:
    repo_id = str(uuid.uuid4())
    ast = PhpAstScannerResult.model_validate(
        {
            "ast_schema_version": "1.0",
            "php_runtime_version": "8.3.37",
            "nikic_version": "5.10.0",
            "target_php_version": "8.3",
            "scanned_files_count": 1,
            "total_records_count": 10,
            "files": [
                {
                    "relative_path": "src/DecoyController.php",
                    "line_count": 40,
                    "use_imports": [
                        {
                            "fqn": "PDO",
                            "alias": "PDO",
                            "kind": "normal",
                            "line_start": 3,
                            "line_end": 3,
                        }
                    ],
                    "declarations": [
                        {
                            "kind": "class",
                            "name": "StubController",
                            "fqn": "App\\StubController",
                            "line_start": 5,
                            "line_end": 11,
                            "methods": [
                                {
                                    "name": "index",
                                    "visibility": "public",
                                    "body_stmt_count": 1,
                                    "has_non_trivial_body": False,
                                    "line_start": 7,
                                    "line_end": 10,
                                }
                            ],
                        }
                    ],
                    "method_calls": [
                        {
                            "object_expr": "$this->approvalService",
                            "method_name": "get",
                            "arg_count": 1,
                            "first_str_arg": "42",
                            "symbol_name": "App\\DecoyController::run",
                            "line_start": 15,
                            "line_end": 15,
                        },
                        {
                            "object_expr": "$redisClient",
                            "method_name": "get",
                            "arg_count": 1,
                            "first_str_arg": "session:1",
                            "symbol_name": "App\\DecoyController::run",
                            "line_start": 16,
                            "line_end": 16,
                        },
                        {
                            "object_expr": "$request",
                            "method_name": "query",
                            "arg_count": 1,
                            "first_str_arg": "page",
                            "symbol_name": "App\\DecoyController::run",
                            "line_start": 17,
                            "line_end": 17,
                        },
                    ],
                    "function_calls": [
                        {
                            "function_name": "empty",
                            "arg_count": 1,
                            "first_str_arg": "$rows",
                            "symbol_name": "App\\DecoyController::run",
                            "line_start": 18,
                            "line_end": 18,
                        },
                        {
                            "function_name": "hash_equals",
                            "arg_count": 2,
                            "symbol_name": "App\\DecoyController::otherMethod",
                            "line_start": 25,
                            "line_end": 25,
                        },
                    ],
                    "superglobal_accesses": [
                        {
                            "superglobal": "$_SERVER",
                            "key": "HTTP_X_CUSTOM_TRACE",
                            "symbol_name": "App\\DecoyController::run",
                            "line_start": 19,
                            "line_end": 19,
                        },
                        {
                            "superglobal": "$_SERVER",
                            "key": "HTTP_AUTHORIZATION",
                            "symbol_name": "App\\DecoyController::run",
                            "line_start": 20,
                            "line_end": 20,
                        },
                    ],
                }
            ],
        }
    )

    cap_map = GenericPhpAdapter().build_capability_map(
        repo_source_id=repo_id,
        snapshot_hash="d" * 64,
        total_files_in_archive=1,
        excluded_files_count=0,
        ast_result=ast,
        composer=ComposerInspectionResult(
            declared_php_constraint="^8.3",
            parser_target_version="8.3",
            resolution_status="range_resolved",
            limitation_note=None,
        ),
    )

    assert cap_map.routes == []
    assert cap_map.external_http_clients == []
    assert cap_map.persistence_models == []
    assert cap_map.validation_rules == []
    assert cap_map.config_references == []
    assert cap_map.controllers[0].implementation_status == "inferred"
    assert len(cap_map.auth_and_middleware) == 1
    assert cap_map.auth_and_middleware[0].implementation_status == "partially_implemented"


def test_secret_redaction_covers_truncated_excerpts_logs_stderr_and_pydantic_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Truncated multi-line PHP excerpts without closing quotes must mask secrets
    truncated_samples = [
        "'password' => 'CANARY_UNCLOSED_KV_111",
        "new PDO($dsn, 'svc', 'CANARY_UNCLOSED_PDO_222",
        "define('WEBHOOK_SECRET', 'CANARY_UNCLOSED_DEF_333",
        "hash_hmac('sha256', $payload, 'CANARY_UNCLOSED_HMAC_444",
        "curl_setopt($ch, CURLOPT_USERPWD, 'svc:CANARY_UNCLOSED_CURL_555",
        "-----BEGIN PRIVATE KEY-----\nCANARY_PEM_BODY_666",
    ]
    for raw in truncated_samples:
        masked = redact_php_evidence(raw)
        assert masked is not None
        assert "CANARY_" not in masked

    # 2. Logging filter + JsonLogFormatter + redact_string must strip tokens & inline headers
    log_msg = (
        "Failed calling https://user:pw@api.example/v1 with "
        "Authorization: Bearer CANARY_BEARER_777 "
        "sk_live_CANARY_STRIPE_888 X-API-Key: CANARY_HEADER_999"
    )
    redacted_msg = redact_string(log_msg)
    for canary in ("CANARY_BEARER_777", "CANARY_STRIPE_888", "CANARY_HEADER_999"):
        assert canary not in redacted_msg
    assert "Basic auth" in redact_string("Legacy callers use Basic auth and Basic authentication.")
    assert "CANARY_BASIC_888" not in redact_string("Basic CANARY_BASIC_888")
    assert "dXNlcjpwYXNz" not in redact_string("Authorization: Basic dXNlcjpwYXNz")

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(SecretRedactionFilter())
    handler.setFormatter(JsonLogFormatter())
    test_logger = logging.getLogger("test.review1.redaction")
    test_logger.handlers = [handler]
    test_logger.setLevel(logging.INFO)
    test_logger.propagate = False
    try:
        raise RuntimeError(
            "PDO failure: new PDO('mysql:host=db', 'app', 'CANARY_TRACEBACK_PDO_000')"
        )
    except RuntimeError:
        test_logger.exception(
            "Runner error with Bearer CANARY_LOG_BEARER_111",
            extra={"extra_fields": {"raw_detail": "hash_hmac('sha256', $p, 'CANARY_EXTRA_222')"}},
        )
    logged_json = stream.getvalue()
    assert "CANARY_" not in logged_json

    # 3. Pydantic validation error must never echo raw canary string values
    bad_payload = json.dumps(
        {
            "ast_schema_version": "1.0",
            "php_runtime_version": "8.3.37",
            "nikic_version": "5.10.0",
            "target_php_version": "invalid",
            "scanned_files_count": "CANARY_PYDANTIC_INPUT_LEAK_333",
            "files": [],
        }
    )
    with pytest.raises(AstRunnerValidationError) as val_exc:
        validate_ast_scanner_payload(
            bad_payload.encode("utf-8"),
            allowed_relative_paths=set(),
        )
    assert "CANARY_PYDANTIC_INPUT_LEAK_333" not in str(val_exc.value)

    # 4. Docker runner stderr error paths (transient, validation, output limit) mask canaries
    snapshot = tmp_path / "snap"
    snapshot.mkdir()
    (snapshot / "index.php").write_text("<?php echo 1;\n", encoding="utf-8")
    runner = DockerPhpAstRunner(Settings(_env_file=None, ast_parser_max_stdout_bytes=16))

    def _fake_transient(*_args: object, **_kwargs: object) -> BoundedProcessResult:
        return BoundedProcessResult(
            returncode=125,
            stdout=b"",
            stderr=b"Fatal: Bearer CANARY_STDERR_TRANSIENT_444 failed\n",
        )

    monkeypatch.setattr("app.services.analysis.ast_runner.run_bounded_subprocess", _fake_transient)
    with pytest.raises(AstRunnerTransientError) as tr_exc:
        runner.run_scan(
            snapshot_dir=snapshot,
            allowed_relative_paths={"index.php"},
            target_php_version="8.3",
            job_id=uuid.uuid4(),
            attempt=1,
        )
    assert "CANARY_STDERR_TRANSIENT_444" not in str(tr_exc.value)

    def _fake_validation_exit(*_args: object, **_kwargs: object) -> BoundedProcessResult:
        return BoundedProcessResult(
            returncode=2,
            stdout=b"",
            stderr=b"Parser crash: new PDO('mysql:h=1', 'u', 'CANARY_STDERR_VAL_555')\n",
        )

    monkeypatch.setattr(
        "app.services.analysis.ast_runner.run_bounded_subprocess",
        _fake_validation_exit,
    )
    with pytest.raises(AstRunnerValidationError) as exit_exc:
        runner.run_scan(
            snapshot_dir=snapshot,
            allowed_relative_paths={"index.php"},
            target_php_version="8.3",
            job_id=uuid.uuid4(),
            attempt=1,
        )
    assert "CANARY_STDERR_VAL_555" not in str(exit_exc.value)

    def _fake_oversized(*_args: object, **_kwargs: object) -> BoundedProcessResult:
        return BoundedProcessResult(
            returncode=4,
            stdout=b"",
            stderr=b"Warning: 'api_key' => 'CANARY_STDERR_LIMIT_666'\n",
        )

    monkeypatch.setattr("app.services.analysis.ast_runner.run_bounded_subprocess", _fake_oversized)
    with pytest.raises(AstOutputLimitExceededError) as lim_exc:
        runner.run_scan(
            snapshot_dir=snapshot,
            allowed_relative_paths={"index.php"},
            target_php_version="8.3",
            job_id=uuid.uuid4(),
            attempt=1,
        )
    assert "CANARY_STDERR_LIMIT_666" not in str(lim_exc.value)


def test_config_inspector_blocks_yaml_bombs_enforces_totals_and_masks_routes(
    tmp_path: Path,
) -> None:
    repo_id = str(uuid.uuid4())
    (tmp_path / "config").mkdir()

    # Nested alias ("Billion Laughs") YAML bomb must be rejected immediately
    (tmp_path / "config" / "bomb.yaml").write_text(
        "a: &a ['lol', 'lol', 'lol', 'lol', 'lol']\n"
        "b: &b [*a, *a, *a, *a, *a]\n"
        "c: &c [*b, *b, *b, *b, *b]\n"
        "d: &d [*c, *c, *c, *c, *c]\n",
        encoding="utf-8",
    )
    # Normal non-nested anchor must still succeed while route secrets get redacted
    (tmp_path / "config" / "routes.yaml").write_text(
        "defaults: &defaults\n"
        "  timeout: 5\n"
        "webhook:\n"
        "  path: /hooks?token=CANARY_YAML_PATH_TOKEN_111\n"
        "  methods: [POST]\n"
        "  controller: App\\HookController::handle\n",
        encoding="utf-8",
    )
    (tmp_path / "config" / "extra.json").write_text(
        json.dumps({"service": {"url": "https://api.example"}}),
        encoding="utf-8",
    )

    res = inspect_static_config_files(
        tmp_path,
        included_paths=["config/bomb.yaml", "config/routes.yaml", "config/extra.json"],
        repo_source_id=repo_id,
    )
    assert any("alias or node bounds" in w for w in res.warnings)
    assert "CANARY_YAML_PATH_TOKEN_111" not in json.dumps(
        [r.model_dump(mode="json") for r in res.routes]
    )

    budget_res = inspect_static_config_files(
        tmp_path,
        included_paths=["config/routes.yaml", "config/extra.json"],
        repo_source_id=repo_id,
        max_files=1,
    )
    assert any("file or byte budget" in w for w in budget_res.warnings)


def test_generic_adapter_scopes_auth_inheritance_and_group_closures() -> None:
    repo_id = str(uuid.uuid4())
    ast = PhpAstScannerResult.model_validate(
        {
            "ast_schema_version": "1.0",
            "php_runtime_version": "8.3.37",
            "nikic_version": "5.10.0",
            "target_php_version": "8.3",
            "scanned_files_count": 2,
            "total_records_count": 12,
            "files": [
                {
                    "relative_path": "src/Controller.php",
                    "line_count": 40,
                    "declarations": [
                        {
                            "kind": "class",
                            "name": "BaseCtrl",
                            "fqn": "App\\BaseCtrl",
                            "is_abstract": True,
                            "line_start": 3,
                            "line_end": 12,
                            "methods": [
                                {
                                    "name": "requireBearer",
                                    "visibility": "protected",
                                    "body_stmt_count": 2,
                                    "has_non_trivial_body": True,
                                    "line_start": 5,
                                    "line_end": 10,
                                }
                            ],
                        },
                        {
                            "kind": "class",
                            "name": "OrderCtrl",
                            "fqn": "App\\OrderCtrl",
                            "extends": "App\\BaseCtrl",
                            "line_start": 14,
                            "line_end": 35,
                            "methods": [
                                {
                                    "name": "create",
                                    "visibility": "public",
                                    "body_stmt_count": 2,
                                    "has_non_trivial_body": True,
                                    "line_start": 16,
                                    "line_end": 22,
                                },
                                {
                                    "name": "publicHealth",
                                    "visibility": "public",
                                    "body_stmt_count": 1,
                                    "has_non_trivial_body": True,
                                    "line_start": 24,
                                    "line_end": 29,
                                },
                            ],
                        },
                    ],
                    "method_calls": [
                        {
                            "object_expr": "$this",
                            "method_name": "requireBearer",
                            "arg_count": 0,
                            "symbol_name": "App\\OrderCtrl::create",
                            "line_start": 18,
                            "line_end": 18,
                        }
                    ],
                    "superglobal_accesses": [
                        {
                            "superglobal": "$_SERVER",
                            "key": "HTTP_AUTHORIZATION",
                            "symbol_name": "App\\BaseCtrl::requireBearer",
                            "line_start": 7,
                            "line_end": 7,
                        }
                    ],
                },
                {
                    "relative_path": "routes/api.php",
                    "line_count": 20,
                    "method_calls": [
                        {
                            "object_expr": "$user",
                            "method_name": "get",
                            "arg_count": 1,
                            "first_str_arg": "role",
                            "route_prefix": "/api/v1",
                            "is_group_router_var": False,
                            "line_start": 5,
                            "line_end": 5,
                        },
                        {
                            "object_expr": "$r",
                            "method_name": "post",
                            "arg_count": 2,
                            "first_str_arg": "/orders",
                            "second_str_arg": "App\\OrderCtrl::create",
                            "route_prefix": "/api/v1",
                            "route_middleware": ["JwtAuth"],
                            "is_group_router_var": True,
                            "line_start": 6,
                            "line_end": 6,
                        },
                        {
                            "object_expr": "$router",
                            "method_name": "get",
                            "arg_count": 2,
                            "first_str_arg": "/health",
                            "second_str_arg": "App\\OrderCtrl::publicHealth",
                            "line_start": 10,
                            "line_end": 10,
                        },
                    ],
                },
            ],
        }
    )

    cap = GenericPhpAdapter().build_capability_map(
        repo_source_id=repo_id,
        snapshot_hash="f" * 64,
        total_files_in_archive=2,
        excluded_files_count=0,
        ast_result=ast,
        composer=ComposerInspectionResult(
            declared_php_constraint="^8.3",
            parser_target_version="8.3",
            resolution_status="exact",
            limitation_note=None,
        ),
    )

    route_map = {(r.method, r.path): r for r in cap.routes}
    assert len(route_map) == 2
    assert ("GET", "/api/v1/<dynamic>") not in route_map
    assert ("POST", "/api/v1/orders") in route_map
    assert ("GET", "/health") in route_map
    assert "Authorization" in route_map[("POST", "/api/v1/orders")].auth_guards
    assert "JwtAuth" in route_map[("POST", "/api/v1/orders")].middleware
    assert route_map[("GET", "/health")].auth_guards == []
