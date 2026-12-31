"""Unit tests for Phase 3.4 framework detection registry, LaravelAdapter, and SymfonyAdapter."""

from __future__ import annotations

import uuid
from pathlib import Path

from app.schemas.capability_map import PhpAstScannerResult
from app.services.analysis import (
    ComposerInspectionResult,
    GenericPhpAdapter,
    LaravelAdapter,
    SymfonyAdapter,
    detect_primary_framework_candidate,
    inspect_static_config_files,
    select_framework_adapter,
)


def _composer(*pkgs: tuple[str, str]) -> ComposerInspectionResult:
    from app.schemas.capability_map import ComposerPackageRef

    return ComposerInspectionResult(
        declared_php_constraint="^8.2",
        parser_target_version="8.2",
        resolution_status="exact",
        limitation_note=None,
        packages=[
            ComposerPackageRef(name=n, version_constraint=v, section="require")
            for n, v in pkgs
        ],
    )


def test_framework_detection_registry_selects_laravel_symfony_and_generic_fallback() -> None:
    minimal_ast = PhpAstScannerResult(
        ast_schema_version="1.0",
        php_runtime_version="8.3.37",
        nikic_version="5.10.0",
        target_php_version="8.2",
        scanned_files_count=0,
        total_records_count=0,
        files=[],
    )

    assert (
        detect_primary_framework_candidate(
            ast_result=minimal_ast,
            composer=_composer(("laravel/framework", "^11.0")),
        )
        == "laravel"
    )
    assert isinstance(
        select_framework_adapter(
            ast_result=minimal_ast,
            composer=_composer(("laravel/lumen-framework", "^10.0")),
        ),
        LaravelAdapter,
    )

    assert isinstance(
        select_framework_adapter(
            ast_result=minimal_ast,
            composer=_composer(("symfony/framework-bundle", "^7.1")),
        ),
        SymfonyAdapter,
    )

    # Decoy: only symfony/http-client (NOT symfony framework) must stay generic_php
    decoy_adapter = select_framework_adapter(
        ast_result=minimal_ast,
        composer=_composer(("psr/log", "^3.0"), ("symfony/http-client", "^7.0")),
    )
    assert isinstance(decoy_adapter, GenericPhpAdapter)
    assert type(decoy_adapter) is GenericPhpAdapter


def test_laravel_adapter_extracts_api_resource_form_request_eloquent_and_only_middleware() -> None:
    repo_id = str(uuid.uuid4())
    ast = PhpAstScannerResult.model_validate(
        {
            "ast_schema_version": "1.0",
            "php_runtime_version": "8.3.37",
            "nikic_version": "5.10.0",
            "target_php_version": "8.2",
            "scanned_files_count": 3,
            "total_records_count": 20,
            "files": [
                {
                    "relative_path": "routes/api.php",
                    "line_count": 12,
                    "use_imports": [
                        {
                            "fqn": "Illuminate\\Support\\Facades\\Route",
                            "alias": "Route",
                            "kind": "normal",
                            "line_start": 3,
                            "line_end": 3,
                        },
                        {
                            "fqn": "App\\Http\\Controllers\\ItemController",
                            "alias": "ItemController",
                            "kind": "normal",
                            "line_start": 4,
                            "line_end": 4,
                        },
                    ],
                    "static_calls": [
                        {
                            "class_name": "Illuminate\\Support\\Facades\\Route",
                            "method_name": "apiResource",
                            "arg_count": 2,
                            "first_str_arg": "items",
                            "second_str_arg": "App\\Http\\Controllers\\ItemController::class",
                            "route_prefix": "/v1",
                            "route_middleware": ["auth:sanctum"],
                            "line_start": 7,
                            "line_end": 7,
                        }
                    ],
                },
                {
                    "relative_path": "app/Http/Requests/CreateItemRequest.php",
                    "line_count": 18,
                    "namespace": "App\\Http\\Requests",
                    "declarations": [
                        {
                            "kind": "class",
                            "name": "CreateItemRequest",
                            "fqn": "App\\Http\\Requests\\CreateItemRequest",
                            "extends": "Illuminate\\Foundation\\Http\\FormRequest",
                            "line_start": 5,
                            "line_end": 17,
                            "methods": [
                                {
                                    "name": "rules",
                                    "visibility": "public",
                                    "body_stmt_count": 1,
                                    "has_non_trivial_body": True,
                                    "line_start": 7,
                                    "line_end": 15,
                                }
                            ],
                        }
                    ],
                    "return_statements": [
                        {
                            "has_value": True,
                            "expr_kind": "Expr_Array",
                            "array_keys": ["sku", "qty"],
                            "array_kv": {"sku": "required|string", "qty": "required|integer"},
                            "symbol_name": "App\\Http\\Requests\\CreateItemRequest::rules",
                            "line_start": 9,
                            "line_end": 13,
                        }
                    ],
                },
                {
                    "relative_path": "app/Http/Controllers/ItemController.php",
                    "line_count": 30,
                    "namespace": "App\\Http\\Controllers",
                    "declarations": [
                        {
                            "kind": "class",
                            "name": "ItemController",
                            "fqn": "App\\Http\\Controllers\\ItemController",
                            "extends": "Illuminate\\Routing\\Controller",
                            "line_start": 5,
                            "line_end": 28,
                            "methods": [
                                {
                                    "name": "__construct",
                                    "visibility": "public",
                                    "body_stmt_count": 1,
                                    "has_non_trivial_body": True,
                                    "line_start": 7,
                                    "line_end": 10,
                                },
                                {
                                    "name": "index",
                                    "visibility": "public",
                                    "body_stmt_count": 1,
                                    "has_non_trivial_body": True,
                                    "line_start": 12,
                                    "line_end": 15,
                                },
                                {
                                    "name": "store",
                                    "visibility": "public",
                                    "params": [
                                        {
                                            "name": "req",
                                            "type_hint": "App\\Http\\Requests\\CreateItemRequest",
                                        }
                                    ],
                                    "body_stmt_count": 2,
                                    "has_non_trivial_body": True,
                                    "line_start": 17,
                                    "line_end": 22,
                                },
                                {
                                    "name": "destroy",
                                    "visibility": "public",
                                    "body_stmt_count": 1,
                                    "has_non_trivial_body": True,
                                    "line_start": 24,
                                    "line_end": 27,
                                },
                            ],
                        },
                        {
                            "kind": "class",
                            "name": "EmptyShellModel",
                            "fqn": "App\\Models\\EmptyShellModel",
                            "extends": "Illuminate\\Database\\Eloquent\\Model",
                            "line_start": 29,
                            "line_end": 30,
                        },
                    ],
                    "method_calls": [
                        {
                            "object_expr": "$this",
                            "method_name": "middleware",
                            "arg_count": 1,
                            "first_str_arg": "can:delete-items",
                            "symbol_name": "App\\Http\\Controllers\\ItemController::__construct",
                            "line_start": 8,
                            "line_end": 8,
                        },
                        {
                            "object_expr": "$this->middleware('can:delete-items')",
                            "method_name": "only",
                            "arg_count": 1,
                            "first_str_arg": "array(destroy)",
                            "symbol_name": "App\\Http\\Controllers\\ItemController::__construct",
                            "line_start": 8,
                            "line_end": 8,
                        },
                    ],
                },
            ],
        }
    )

    cap = LaravelAdapter().build_capability_map(
        repo_source_id=repo_id,
        snapshot_hash="1" * 64,
        total_files_in_archive=3,
        excluded_files_count=0,
        ast_result=ast,
        composer=_composer(("laravel/framework", "^11.0")),
    )
    assert cap.framework_detection.primary_framework == "laravel"
    route_map = {(r.method, r.path): r for r in cap.routes}
    assert ("POST", "/v1/items") in route_map
    assert {"sku", "qty"}.issubset(set(route_map[("POST", "/v1/items")].request_params))
    assert "auth:sanctum" in route_map[("POST", "/v1/items")].auth_guards
    # Scoped only(['destroy']) middleware must NOT leak onto index!
    assert not any("can:delete-items" in g for g in route_map[("GET", "/v1/items")].auth_guards)
    assert any(
        "can:delete-items" in g for g in route_map[("DELETE", "/v1/items/{item}")].auth_guards
    )
    empty_model = next(p for p in cap.persistence_models if p.entity_name == "EmptyShellModel")
    assert empty_model.implementation_status == "partially_implemented"


def test_symfony_adapter_handles_security_yaml_assert_attributes_doctrine_and_malformed_yaml(
    tmp_path: Path,
) -> None:
    repo_id = str(uuid.uuid4())
    (tmp_path / "config" / "packages").mkdir(parents=True)
    (tmp_path / "config" / "packages" / "security.yaml").write_text(
        "security:\n"
        "  firewalls:\n"
        "    api:\n"
        "      stateless: true\n"
        "      http_basic:\n"
        "        realm: Secured\n"
        "  access_control:\n"
        "    - { path: ^/api/admin, roles: [ROLE_ADMIN] }\n",
        encoding="utf-8",
    )
    (tmp_path / "config" / "services.yaml").write_text(
        "services:\n  App\\Contract\\PayInterface: '@App\\Service\\StripePay'\n",
        encoding="utf-8",
    )
    (tmp_path / "config" / "broken.yaml").write_text("bad: [1, 2\n", encoding="utf-8")

    cfg = inspect_static_config_files(
        tmp_path,
        included_paths=[
            "config/packages/security.yaml",
            "config/services.yaml",
            "config/broken.yaml",
        ],
        repo_source_id=repo_id,
    )
    assert any("Malformed YAML" in w or "malformed YAML" in w for w in cfg.warnings)
    assert cfg.service_bindings["App\\Contract\\PayInterface"] == "App\\Service\\StripePay"

    ast = PhpAstScannerResult.model_validate(
        {
            "ast_schema_version": "1.0",
            "php_runtime_version": "8.3.37",
            "nikic_version": "5.10.0",
            "target_php_version": "8.2",
            "scanned_files_count": 2,
            "total_records_count": 12,
            "files": [
                {
                    "relative_path": "src/Dto/PayDto.php",
                    "line_count": 15,
                    "namespace": "App\\Dto",
                    "use_imports": [
                        {
                            "fqn": "Symfony\\Component\\Validator\\Constraints",
                            "alias": "Assert",
                            "kind": "normal",
                            "line_start": 3,
                            "line_end": 3,
                        }
                    ],
                    "declarations": [
                        {
                            "kind": "class",
                            "name": "PayDto",
                            "fqn": "App\\Dto\\PayDto",
                            "line_start": 5,
                            "line_end": 14,
                            "properties": [
                                {
                                    "name": "reference",
                                    "visibility": "public",
                                    "type_hint": "string",
                                    "attributes": [
                                        {
                                            "name": "Assert\\NotBlank",
                                            "line_start": 7,
                                            "line_end": 7,
                                        }
                                    ],
                                    "line_start": 8,
                                    "line_end": 8,
                                }
                            ],
                        }
                    ],
                },
                {
                    "relative_path": "src/Controller/PayController.php",
                    "line_count": 25,
                    "namespace": "App\\Controller",
                    "declarations": [
                        {
                            "kind": "class",
                            "name": "PayController",
                            "fqn": "App\\Controller\\PayController",
                            "extends": (
                                "Symfony\\Bundle\\FrameworkBundle\\Controller\\AbstractController"
                            ),
                            "line_start": 5,
                            "line_end": 24,
                            "methods": [
                                {
                                    "name": "adminMetrics",
                                    "visibility": "public",
                                    "attributes": [
                                        {
                                            "name": "Symfony\\Component\\Routing\\Attribute\\Route",
                                            "str_args": ["/api/admin/metrics"],
                                            "named_args": {"methods": "array(GET)"},
                                            "line_start": 7,
                                            "line_end": 7,
                                        }
                                    ],
                                    "body_stmt_count": 1,
                                    "has_non_trivial_body": True,
                                    "line_start": 8,
                                    "line_end": 11,
                                },
                                {
                                    "name": "submitPay",
                                    "visibility": "public",
                                    "params": [{"name": "dto", "type_hint": "App\\Dto\\PayDto"}],
                                    "attributes": [
                                        {
                                            "name": "Symfony\\Component\\Routing\\Attribute\\Route",
                                            "str_args": ["/api/pay"],
                                            "named_args": {"methods": "array(POST)"},
                                            "line_start": 13,
                                            "line_end": 13,
                                        }
                                    ],
                                    "body_stmt_count": 1,
                                    "has_non_trivial_body": True,
                                    "line_start": 14,
                                    "line_end": 20,
                                },
                            ],
                        }
                    ],
                },
            ],
        }
    )

    cap = SymfonyAdapter().build_capability_map(
        repo_source_id=repo_id,
        snapshot_hash="2" * 64,
        total_files_in_archive=5,
        excluded_files_count=0,
        ast_result=ast,
        composer=_composer(("symfony/framework-bundle", "^7.1")),
        config_result=cfg,
    )
    assert cap.framework_detection.primary_framework == "symfony"
    route_map = {(r.method, r.path): r for r in cap.routes}
    assert "ROLE_ADMIN" in route_map[("GET", "/api/admin/metrics")].auth_guards
    assert "ROLE_ADMIN" not in route_map[("POST", "/api/pay")].auth_guards
    assert "reference" in route_map[("POST", "/api/pay")].request_params
    assert any(
        rel.relation == "injects"
        and rel.source_symbol == "App\\Contract\\PayInterface"
        and rel.target_symbol == "App\\Service\\StripePay"
        for rel in cap.relationships
    )


def test_laravel_api_resource_respects_only_and_except_filters(tmp_path: Path) -> None:
    """`Route::apiResource` and `Route::resource` filter actions by `only` and `except`."""
    repo_id = str(uuid.uuid4())
    cfg = inspect_static_config_files(
        snapshot_dir=tmp_path,
        included_paths=[],
        repo_source_id=repo_id,
    )
    ast = PhpAstScannerResult.model_validate(
        {
            "ast_schema_version": "1.0",
            "php_runtime_version": "8.3.37",
            "nikic_version": "5.10.0",
            "target_php_version": "8.4",
            "scanned_files_count": 1,
            "total_records_count": 3,
            "files": [
                {
                    "relative_path": "routes/api.php",
                    "line_count": 12,
                    "static_calls": [
                        {
                            "class_name": "Illuminate\\Support\\Facades\\Route",
                            "method_name": "apiResource",
                            "arg_count": 3,
                            "first_str_arg": "payouts",
                            "second_str_arg": "App\\Http\\Controllers\\PayoutController",
                            "all_str_args": [
                                "payouts",
                                "App\\Http\\Controllers\\PayoutController",
                            ],
                            "array_keys": ["only"],
                            "array_kv": {"only": "array(index,show)"},
                            "line_start": 3,
                            "line_end": 3,
                            "excerpt": (
                                "Route::apiResource('payouts', PayoutController::class, "
                                "['only' => ['index', 'show']])"
                            ),
                        },
                        {
                            "class_name": "Illuminate\\Support\\Facades\\Route",
                            "method_name": "apiResource",
                            "arg_count": 2,
                            "first_str_arg": "refunds",
                            "second_str_arg": "App\\Http\\Controllers\\RefundController",
                            "all_str_args": [
                                "refunds",
                                "App\\Http\\Controllers\\RefundController",
                            ],
                            "line_start": 5,
                            "line_end": 5,
                            "excerpt": (
                                "Route::apiResource('refunds', RefundController::class)"
                                "->except(['destroy'])"
                            ),
                        },
                    ],
                    "method_calls": [
                        {
                            "object_expr": "{expr:Expr_StaticCall}",
                            "method_name": "except",
                            "arg_count": 1,
                            "first_str_arg": "array(destroy)",
                            "all_str_args": ["array(destroy)"],
                            "line_start": 5,
                            "line_end": 5,
                            "excerpt": (
                                "Route::apiResource('refunds', RefundController::class)"
                                "->except(['destroy'])"
                            ),
                        }
                    ],
                }
            ],
        }
    )
    cap = LaravelAdapter().build_capability_map(
        repo_source_id=repo_id,
        snapshot_hash="3" * 64,
        total_files_in_archive=2,
        excluded_files_count=0,
        ast_result=ast,
        composer=_composer(("laravel/framework", "^11.0")),
        config_result=cfg,
    )
    payout_routes = {(r.method, r.path) for r in cap.routes if "payout" in r.path}
    assert payout_routes == {("GET", "/payouts"), ("GET", "/payouts/{payout}")}
    refund_routes = {(r.method, r.path) for r in cap.routes if "refund" in r.path}
    assert ("DELETE", "/refunds/{refund}") not in refund_routes
    assert ("POST", "/refunds") in refund_routes

